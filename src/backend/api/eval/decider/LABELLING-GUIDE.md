# Golden-set labelling guide (Decider experiment, 2026-11-27)

The rules the Opus labellers followed for `golden.jsonl`. They come from the decided
list in `docs/implementations/expandingSubcategories/README.md` and the level rules of
the retired laptop enricher's taxonomy skill (restated under Levels below). Where the
two disagree, the README's 2026-11-27 decisions win (they move some roles between
categories). The labeller never sees Decider output.

**Updated 2026-11-29** (user decisions, see
`docs/implementations/financeSplitManagerLevel/EXPERIMENT.md`): `finance_accounting` is
split into `finance` and `accounting`, and management-tier "<function> Manager" titles
are level `manager` (Levels rule 5).

For each job, give:
- `category`: exactly one of the 7 categories below.
- `level`: exactly one of the 7 levels below.
- `subcategories`: 0 to 2 slugs from **the chosen category's own list**, most specific
  first. `[]` is a normal answer when nothing fits or the posting doesn't say.
- `fits_no_category`: `true` only for roles none of the 7 categories cover (see below).
  Still give your closest category and level; the row is left out of scoring.
- `why`: two sentences naming the decisive signal for the category and the level.

Read the responsibilities, not just the title. A title-only posting is labelled from the
title and company alone.

## Categories

**The key boundary: anyone whose job is writing production code is software engineering**,
whatever team they sit on, whatever the company makes, and even when the code is support
tooling, firmware or a customer's integration.

| category | who |
|---|---|
| `software_engineering` | Writes and ships production code: software, backend, frontend, full-stack, platform, infrastructure, mobile, SRE/DevOps, security engineers; data, analytics and ML engineers; firmware, embedded and driver engineers; forward-deployed engineers; research scientists and research engineers who build and train models; applied scientists; managers of these teams. |
| `hardware_engineer` | Designs, builds, tests or manufactures physical hardware: electrical, mechanical, silicon, RF, systems integration, hardware test, manufacturing and process engineering; managers of these teams. Writing production firmware or software is NOT this — it is software engineering. |
| `product_manager` | Owns product direction (roadmap, requirements, what gets built and why): product managers, product owners, technical and growth PMs. |
| `data_scientist` | Analysis, statistics and modelling that is not model research: product analytics and experimentation scientists, decision scientists, quantitative researchers in finance, domain scientists, and data scientists with ML in the title ("ML Scientist", "AI Scientist", "Data Scientist, ML"). |
| `growth` | Marketing and communications: demand gen, field and event marketing, product marketing, brand, content, comms, PR, community, social, performance, lifecycle, CRM, SEO. Brand and marketing designers too. |
| `design` | Designs the product experience without shipping production code: product designers, UI, UX, interaction and visual product designers, UX researchers (qualitative and quantitative), and managers of these teams. Design engineers who ship production UI code are `software_engineering`; brand, marketing and creative designers are `growth`; chip, mechanical and other hardware "design engineers" are `hardware_engineer`. |
| `business_ops` | Everything else a company hires for: sales, customer success and support, solutions and sales engineers, program/project/TPM roles, legal, compliance, risk, finance, accounting, supply chain, procurement, recruiting, HR, operations, strategy, data and BI analysts who query and report without production code, security analysts who monitor and respond without writing code. |

### Moves decided on 2026-11-27 (these override today's prod labels)
- **Research scientists** (AI/ML research, "Research Scientist", "Research Engineer", "AI Researcher") are `software_engineering` + `ai_research`. **Applied scientists** are `software_engineering` + `ml_engineering`. A plain "Data Scientist" stays `data_scientist`, including ML-titled data scientists. A research scientist in a non-ML science (chemistry, biology, materials, human factors) is not `ai_research`: label the role by what it does (often `hardware_engineer` or `data_scientist`).
- **Firmware, embedded and driver engineers** are `software_engineering` + `embedded_systems`, even inside a hardware org.
- **Security engineers** who write code are `software_engineering` + `security`, even inside an IT or business org. Security analysts, SOC analysts and GRC roles that don't write production code are `business_ops`.
- **Forward Deployed Engineers** are `software_engineering` + `forward_deployed`, even when the body is customer-facing. Forward Deployed *Strategists*, TPMs, engagement managers and recruiters are `business_ops`.
- **Support engineers**: a role that writes production code (support tooling, a support feedback loop, product fixes) is `software_engineering`. A role that troubleshoots customer issues, runs escalations and handles tickets is `business_ops` + `customer_success_support`.
- **Solutions / sales engineers, solutions architects, customer engineers** are `business_ops` + `solutions_engineering` unless their main output is committed product code.
- **Growth engineers** are `software_engineering` + `growth_engineering`. A growth marketer is `growth`.
- **Program, project, delivery and TPM roles** are `business_ops` + `program_project_mgmt`, even with "Engineering" or "Member of Technical Staff" around them.
- **"Member of Technical Staff"** is a house title: `software_engineering` unless its qualifier or body says otherwise (TPM → `business_ops`, foundational research → `software_engineering` + `ai_research`, metric/eval analysis → `data_scientist`).
- **An engineering manager's category is the discipline they manage.**

### Moves decided on 2026-12-02 (the design category)
- **Product, UI, UX, interaction and visual product designers** are `design` + `product_design`. A "UI Designer" and a "Product Designer" are the same subcategory.
- **UX researchers and user researchers** are `design` + `ux_research`, including quantitative UX researchers (until now `data_scientist`).
- **Design engineers** who ship production UI code ("Design Engineer" at a software company, "UX Engineer", "Design Technologist") stay `software_engineering` + `frontend`: the code rule above wins. A hardware "design engineer" stays `hardware_engineer`, and so does a "Product Design Engineer" at a company that makes physical products (that title usually means mechanical design): decide by the body, or by what the company makes when there is no body.
- **Brand, marketing, graphic and creative designers** stay `growth` + `brand_content_comms`.
- **Design program managers and design operations** are `business_ops` + `program_project_mgmt`. A manager of designers is `design`, with the subcategory of the team they lead.

### fits_no_category
Set `fits_no_category: true` for roles none of the 7 categories cover:
- **trades, technicians and facilities**: technicians of any kind, electricians, HVAC, machinists, welders, assemblers, operators, maintenance, custodial, warehouse and facilities staff, data-center site technicians.

Never invent an 8th category.

## Subcategories, per category

Use only the list for the category you chose. Pick by the deliverable, never by an AI mention or the company's mission. 0 to 2 slugs, primary first. `full_stack` is never combined with `frontend` or `backend`.

### software_engineering (19)
| slug | the role's core deliverable |
|---|---|
| `ai_engineering` | Product features on a model it did not train: prompting, RAG, agents, evals, LLM integration. |
| `ai_research` | AI and ML research: research scientists and research engineers who invent, train and evaluate new models (pre-training, alignment, RL, multimodal research). |
| `backend` | Server-side code for the product's own users or client apps: APIs, services, business logic. |
| `data_engineering` | Moves and shapes data: pipelines, ETL, warehouses, streaming, data models. |
| `devops_sre` | Keeps other teams shipping and running: CI/CD, on-call, SLOs, reliability, observability, incident response. |
| `embedded_systems` | Code that runs on hardware: firmware, drivers, RTOS, bare metal, flight and mission software. Drivers and anything flashed onto a device are embedded. |
| `forward_deployed` | The FDE function: builds and deploys the product inside specific customers' environments. |
| `frontend` | Owns UI (web or desktop client, design systems) and not the server. |
| `full_stack` | Explicitly owns both frontend and backend. |
| `growth_engineering` | Only with an explicit growth title or mandate: code whose success metric is signups, activation, retention or revenue. Ads jobs go by what they build: ranking → `ml_engineering`, the rest → `backend` or `infrastructure_platform`. |
| `infrastructure_platform` | Code whose consumers are other engineers or services: internal platforms, developer tooling, cloud and distributed infrastructure, storage and compute. Not a catch-all. |
| `low_level_systems` | Compilers, operating systems and kernels, GPU and CUDA work, graphics and rendering, performance engineering. Kernels, OSes, compilers and GPU work are low-level; drivers and on-device firmware are embedded. |
| `ml_engineering` | Trains or fine-tunes models, or builds the systems that train and serve them; applied scientists; ads ranking. Success is a model metric. |
| `mobile` | Ships an iOS or Android app or a mobile SDK. |
| `product_engineering` | Owns a named user-facing product surface end to end and decides what ships. Ownership boilerplate ("high agency", "wear many hats") is not enough. |
| `qa_testing` | Software test coverage or test infrastructure: automation frameworks, QA engineering. Not hardware or silicon validation. |
| `quantitative` | Trading systems, market data, execution, low-latency financial infrastructure. Not payments or banking products. |
| `robotics_autonomy` | Perception, planning, control and autonomy software that acts in the physical world, including simulation for robots and self-driving. Simulation outside robotics gets no subcategory. |
| `security` | Security is the subject and the deliverable is code: appsec, cryptography, detection, security platforms. |

A generic "Software Engineer" with no stated specialty is `[]`.

### hardware_engineer (8)
| slug | covers |
|---|---|
| `manufacturing_process` | Factory and process work (chip fabs included), quality, suppliers, factory automation and controls. |
| `electrical_hardware` | Boards, PCB, power, harnesses, avionics, EMC. |
| `mechanical` | Mechanical, thermal, structures, propulsion, aero. |
| `silicon_design` | RTL, physical design, DFT, analog, CPU and GPU architecture. |
| `hardware_test` | Test, reliability and qualification: proving the product works, not designing it. |
| `silicon_verification` | Proving a chip works, before or after tapeout (design verification, pre- and post-silicon validation). |
| `systems_engineering` | Requirements and integration, GNC, flight and mission systems. |
| `rf_wireless` | RF, wireless, antennas, radar. |

Optics gets no slug.

### business_ops (9)
| slug | covers |
|---|---|
| `sales` | Account executives, account managers, sales reps and leaders, SDRs, BDRs, business development. |
| `customer_success_support` | Customer success managers, support agents, implementation and clinical consultants, engagement managers, onboarding specialists, technical support that troubleshoots customer issues. |
| `solutions_engineering` | Solutions and sales engineers, solutions architects, pre-sales, customer engineers who demo, scope and advise. |
| `program_project_mgmt` | Program, project and delivery managers, TPMs, scrum masters, PMO. |
| `legal_compliance` | Legal, compliance, risk, fraud and AML, GRC, policy. |
| `finance` | Finance, not the books: FP&A, strategic and corporate finance, treasury, financial analysts and finance business partners, corporate development, investor relations. A finance leader over both (Head of Finance, VP Finance, CFO) is `finance`, with `accounting` second when the posting also runs the books. |
| `accounting` | The books: accountants, the close and general ledger, controllership, revenue, technical and fund accounting, tax, audit (internal and external), payroll, AP/AR and billing. |
| `supply_chain_procurement` | Supply chain, sourcing, procurement, buyers, logistics, planning. |
| `recruiting` | Recruiters, sourcers, talent acquisition, recruiting coordinators. |

A business ops job that fits none of these (plain operations, strategy, HR, IT, admin, data analysts) gets `[]`.

### design (2)
| slug | covers |
|---|---|
| `product_design` | Product, UI, UX, interaction and visual product design: the screens, flows and systems people use. |
| `ux_research` | User and UX research, qualitative or quantitative: studies of what users need and do. |

A design job that fits neither (a design leader over both, or a design generalist) gets `[]`.

### growth (4)
| slug | covers |
|---|---|
| `demand_gen_field` | Demand generation, field and event marketing, ABM, campaigns, partner marketing. |
| `product_marketing` | Product marketing. |
| `brand_content_comms` | Brand, content, communications, PR, community, social, creative and brand design. |
| `performance_lifecycle` | Performance and paid marketing, lifecycle, CRM, email, SEO, user acquisition. |

A growth job that fits none (head of marketing, regional marketing generalist) gets `[]`.

### product_manager, data_scientist
No subcategories: always `[]`.

## Levels

| level | matches |
|---|---|
| `intern` | Internship or co-op for a current student who returns to school afterward. |
| `new_grad` | Full-time role specifically for recent graduates: "New Grad", a graduation class year, a university or campus program. |
| `entry` | "Junior", "Associate", Engineer I or grade I, or 0-2 years required, open to early-career people without a recent-grad gate. |
| `mid` | Engineer II or grade II, about 2-4 years, or no explicit seniority signal at all (the default). |
| `senior` | "Senior", "Sr.", "Lead" or "Tech Lead" in the title, Engineer III, or about 5-7 years required when the title has no seniority word. |
| `senior_plus` | "Staff", "Senior Staff", "Principal", "Distinguished", "Fellow", staff-scope "Architect", or about 8+ years required when the title has no seniority word. |
| `manager` | Manages people or holds a management-tier title: Engineering Manager, "Manager, <function>", "Senior Manager, <function>", Director, Head of, VP, a posting that says the role has direct reports, or a management-tier "<function> Manager" (rule 5). |

Rules, in order:
1. **A seniority word in the title sets the tier**, whatever the years say ("Senior" asking for 10+ years is still senior).
2. **Only with no seniority word, use the stated years by their lower bound**: "4+ years" is mid, "5+ years" is senior, "8+ years" is senior_plus. A years figure under "Preferred" still counts.
3. **With neither, choose `mid`.** Difficulty, ownership, agency or mission language is never a seniority signal.
4. **When a title lists two levels** ("Software Engineer II & Senior Software Engineer", "Senior/Staff"), choose the lower one. "Senior Staff" is one level, `senior_plus`.
5. **Manager for people management or a management-tier title.**
   - **Management tier → `manager`**, even when the posting states no direct reports: "<function> Manager" and "Senior <function> Manager" where the function uses Manager as a rank — accounting (general ledger, revenue, technical, fund accounting), finance (FP&A, treasury), audit, payroll, tax, HR and people, recruiting and talent acquisition, office, and any "Operations Manager" (business, site, field, workplace, facilities operations).
   - **Individual roles everywhere → judged by their seniority signals**, never `manager` from the title alone: product, program, project, delivery, account, customer success, client and relationship, partner, partnership and alliance, sourcing, commodity, supply, vendor and category managers, and marketing-channel managers (product, field, partner, performance, lifecycle, content, brand, community marketing).
   - **Any other "<function> Manager"** (compliance, contracts, policy, strategy, sales, solutions, enablement, …) is `manager` only if the posting states reports or a team the person leads; otherwise judge it by its seniority signals.
   - "Tech Lead", "Technical Lead" and "Team Lead" are senior individual contributors unless the posting says they manage people.
6. **A sales "Director"** who is an individual seller (owns accounts or a quota, no team mentioned) is not `manager`; label it `senior_plus`. A director who leads a sales team is `manager`.
7. **"Member of Technical Staff" is not a seniority signal**: bare MTS is `mid` unless a level word or years say otherwise. AMTS is entry, SMTS senior, LMTS and PMTS senior_plus.
8. **Intern vs new grad**: a student who returns to school is `intern`, even with a class year. When unsure between `new_grad` and `entry`, choose `entry`.
