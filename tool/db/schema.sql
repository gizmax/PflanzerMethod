-- Pflanzer tool — SQLite schema v0
-- Apply via: python3 tool/db/migrate.py
-- Source of truth for FastAPI SQLModel + tool/cli/*.py.

PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

-- ==========================================================================
-- projects
-- ==========================================================================
CREATE TABLE IF NOT EXISTS projects (
  id INTEGER PRIMARY KEY,
  slug TEXT UNIQUE NOT NULL,
  name TEXT NOT NULL,
  charter_md TEXT,
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  status TEXT NOT NULL DEFAULT 'draft'
    CHECK (status IN ('draft','charter','triage','session_1','session_2','handoff','killed')),
  decider_name TEXT,
  decider_mandate_from TEXT,
  cpo_escalation_contact TEXT,
  sponsor_name TEXT,
  ai_act_tier TEXT
    CHECK (ai_act_tier IN ('minimal','limited','high','unacceptable')),
  data_class TEXT
    CHECK (data_class IN ('L1','L2','L3','L4')),
  throwaway_or_evolve TEXT DEFAULT 'evolve'
    CHECK (throwaway_or_evolve IN ('throwaway','evolve')),
  -- ADR-0005 v0.4: throwaway = explicit opt-in, requires one of 3 use cases
  throwaway_rationale TEXT,
  capacity_profile TEXT
    CHECK (capacity_profile IN ('default','regulated','audit-grade')),
  -- Stupeň metody (00-lean-pflanzer.md § Tři stupně, ADR-0021); NULL = neznámý (legacy)
  tier TEXT
    CHECK (tier IN ('quick','lean','full')),
  capacity_person_days INTEGER,
  xyz_hypothesis TEXT,
  primary_lagging_metric TEXT,
  leading_metric TEXT,
  guardrail_metric TEXT,
  kill_criteria TEXT,
  reinforcement_t7 TEXT,
  reinforcement_t30 TEXT,
  reinforcement_t60 TEXT,
  reinforcement_t90 TEXT,
  reinforcement_budget_pd REAL,
  -- Production-ready fields (3-session path) ---------------------------------
  target_repo_url TEXT,                  -- git URL kam exportujeme kód
  target_branch TEXT DEFAULT 'main',     -- výchozí branch (vetvy se feat/<slug>-...)
  -- Audit N8: více target repozitářů / monorepo workspace (JSON pole
  -- [{role, url, branch, workspace}]); NULL = odvoď z target_repo_url.
  target_repos TEXT,
  production_readiness_target INTEGER DEFAULT 80
    CHECK (production_readiness_target BETWEEN 0 AND 100),
  -- gate score 0..100; pod tímto = nejít do prod, jen pilot
  gate_score_latest INTEGER DEFAULT 0
    CHECK (gate_score_latest BETWEEN 0 AND 100)
);

-- ==========================================================================
-- extracted_code (z vibe-coding tools do našeho repa)
-- ==========================================================================
CREATE TABLE IF NOT EXISTS extracted_code (
  id INTEGER PRIMARY KEY,
  variant_id INTEGER NOT NULL REFERENCES variants(id) ON DELETE CASCADE,
  source_url TEXT NOT NULL,             -- Bolt/v0/Lovable preview URL
  source_repo_url TEXT,                 -- builder GitHub URL (pokud exportováno)
  local_path TEXT NOT NULL,             -- extracted/<slug>/<variant>/
  extraction_method TEXT NOT NULL
    CHECK (extraction_method IN ('worktree','git_clone','manual_paste','builder_api','skeleton','in_repo_branch')),
  files_count INTEGER DEFAULT 0,
  total_loc INTEGER DEFAULT 0,
  extracted_by TEXT NOT NULL,
  extracted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  notes_md TEXT
);

CREATE INDEX IF NOT EXISTS idx_extracted_variant ON extracted_code(variant_id);

-- ==========================================================================
-- quality_gates (production-ready gate runs per variant)
-- ==========================================================================
CREATE TABLE IF NOT EXISTS quality_gates (
  id INTEGER PRIMARY KEY,
  extracted_id INTEGER NOT NULL REFERENCES extracted_code(id) ON DELETE CASCADE,
  gate_type TEXT NOT NULL
    CHECK (gate_type IN ('lint','types','tests','coverage','smoke','acceptance','security','a11y','build','observability')),
  status TEXT NOT NULL
    CHECK (status IN ('pass','warn','fail','skipped','unsupported')),
  details_md TEXT,
  metric_value REAL,                    -- coverage %, error count, etc.
  ran_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  ran_by TEXT
);

CREATE INDEX IF NOT EXISTS idx_quality_extracted ON quality_gates(extracted_id);

CREATE INDEX IF NOT EXISTS idx_projects_status ON projects(status);

-- ==========================================================================
-- roles (per project — vybraná podmnožina z 18-position role catalogu)
-- ==========================================================================
CREATE TABLE IF NOT EXISTS roles (
  id INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  catalog_idx INTEGER NOT NULL,         -- 1..18
  catalog_label TEXT NOT NULL,
  status TEXT NOT NULL
    CHECK (status IN ('mandatory','recommended','optional','excluded')),
  ai_proxy_mode TEXT NOT NULL
    CHECK (ai_proxy_mode IN ('mode_1','mode_2','mode_3')),
  human_owner TEXT,
  expert_agent_path TEXT,
  rationale TEXT,
  UNIQUE (project_id, catalog_idx)
);

CREATE INDEX IF NOT EXISTS idx_roles_project ON roles(project_id);

-- ==========================================================================
-- triage (per project — 4 paralelní async tracks: discovery, security, legal, platform)
-- ==========================================================================
CREATE TABLE IF NOT EXISTS triage (
  id INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  track TEXT NOT NULL
    CHECK (track IN ('discovery','security','legal','platform')),
  status TEXT NOT NULL
    CHECK (status IN ('pending','ok','blocked','deferred')),
  artefact_md TEXT NOT NULL,
  signed_by TEXT,
  signed_at TIMESTAMP,
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (project_id, track)
);

-- ==========================================================================
-- sessions (1 = generative, 2 = decisional, 3 = iterate)
-- ==========================================================================
CREATE TABLE IF NOT EXISTS sessions (
  id INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  type INTEGER NOT NULL CHECK (type IN (1,2,3)),
  starts_at TIMESTAMP,
  ends_at TIMESTAMP,
  decision TEXT
    CHECK (decision IN ('go','iterate','kill','pending','skipped')),
  decision_atribuce TEXT,
  decision_ts TIMESTAMP,
  notes_md TEXT
);

CREATE INDEX IF NOT EXISTS idx_sessions_project ON sessions(project_id);

-- ==========================================================================
-- variants (1-3 mockupy per session 1)
-- ==========================================================================
CREATE TABLE IF NOT EXISTS variants (
  id INTEGER PRIMARY KEY,
  session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  name TEXT NOT NULL,                   -- A, B, C
  builder TEXT NOT NULL
    CHECK (builder IN ('claude-code','codex-cli','cursor','v0','bolt','lovable','stitch','figma-make','manual')),
  prototype_url TEXT NOT NULL,
  description_md TEXT,
  diff_summary_md TEXT,                 -- diff walkthrough (KROK 4.5, audit N10)
  preference_score REAL,                -- 0..1, AI-only deflated max 0.5
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_variants_session ON variants(session_id);

-- ==========================================================================
-- role_preferences (Session 1 — preference matrix per role × variant)
-- 4 dimenze: user_value, effort, risk, strategic_fit (0..1 normalized).
-- commitment_level 0–3 per role (0 = neúčastnit se mezi-session, 3 = co-creation).
-- ==========================================================================
CREATE TABLE IF NOT EXISTS role_preferences (
  id INTEGER PRIMARY KEY,
  variant_id INTEGER NOT NULL REFERENCES variants(id) ON DELETE CASCADE,
  role_id INTEGER NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
  user_value REAL CHECK (user_value BETWEEN 0 AND 1),
  effort REAL CHECK (effort BETWEEN 0 AND 1),
  risk REAL CHECK (risk BETWEEN 0 AND 1),
  strategic_fit REAL CHECK (strategic_fit BETWEEN 0 AND 1),
  commitment_level INTEGER CHECK (commitment_level BETWEEN 0 AND 3),
  rationale TEXT NOT NULL,
  is_ai_only INTEGER NOT NULL DEFAULT 0 CHECK (is_ai_only IN (0, 1)),
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (variant_id, role_id)
);

CREATE INDEX IF NOT EXISTS idx_role_pref_variant ON role_preferences(variant_id);
CREATE INDEX IF NOT EXISTS idx_role_pref_role ON role_preferences(role_id);

-- ==========================================================================
-- feedback (scored per variant per role)
-- ==========================================================================
CREATE TABLE IF NOT EXISTS feedback (
  id INTEGER PRIMARY KEY,
  variant_id INTEGER NOT NULL REFERENCES variants(id) ON DELETE CASCADE,
  role_id INTEGER REFERENCES roles(id) ON DELETE SET NULL,
  severity TEXT NOT NULL
    CHECK (severity IN ('critical','high','medium','low')),
  department TEXT NOT NULL,
  category TEXT NOT NULL,
  score REAL NOT NULL CHECK (score BETWEEN 0 AND 1),
  rationale TEXT NOT NULL,              -- POVINNÉ
  ai_act_dimension TEXT,
  wcag_level TEXT
    CHECK (wcag_level IN ('A','AA','AAA','N/A')),
  is_ai_only BOOLEAN NOT NULL DEFAULT 0,
  submitted_by TEXT NOT NULL,
  submitted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_feedback_variant ON feedback(variant_id);

-- ==========================================================================
-- decisions (decision log per project)
-- ==========================================================================
CREATE TABLE IF NOT EXISTS decisions (
  id INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  type TEXT NOT NULL
    CHECK (type IN ('charter','triage','preference','conflict','handoff','kill','escalation')),
  body_md TEXT NOT NULL,
  atribuce_user TEXT NOT NULL,
  atribuce_ts TIMESTAMP NOT NULL,
  sso_id TEXT
);

CREATE INDEX IF NOT EXISTS idx_decisions_project ON decisions(project_id);

-- ==========================================================================
-- decision_votes (tiché hlasování zástupců v hubu před Rozhodnutím; hub nezapisuje
-- rozhodnutí, jen názory — `pflanzer decide` zůstává jediná cesta)
-- ==========================================================================
CREATE TABLE IF NOT EXISTS decision_votes (
  id INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  voter TEXT NOT NULL,
  choice TEXT NOT NULL CHECK (choice IN ('go','iterate','kill')),
  winner TEXT,
  comment TEXT NOT NULL DEFAULT '',
  iterate_variants TEXT,
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_decision_votes_project ON decision_votes(project_id);

-- ==========================================================================
-- audit_log (DORA 7-letá retence)
-- ==========================================================================
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY,
  ts TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  target_type TEXT,
  target_id INTEGER,
  payload_json TEXT,
  retention_until DATE
);

CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts);
CREATE INDEX IF NOT EXISTS idx_audit_actor ON audit_log(actor);

-- ==========================================================================
-- prompts (DORA 7-letá retence promptů — devil's advocate Útok 8)
-- ==========================================================================
CREATE TABLE IF NOT EXISTS prompts (
  id INTEGER PRIMARY KEY,
  ts TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
  role_id INTEGER REFERENCES roles(id) ON DELETE SET NULL,
  model TEXT NOT NULL,
  prompt_text TEXT NOT NULL,
  response_text TEXT NOT NULL,
  retention_until DATE NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_prompts_project ON prompts(project_id);
CREATE INDEX IF NOT EXISTS idx_prompts_ts ON prompts(ts);

-- ==========================================================================
-- outcomes (audit N4 — measures the method's core claim)
-- milestone 'ship' = automatic measurement from the target repo
-- (`retro.py measure`: loc_winner, loc_merged_unchanged, loc_reused_pct,
-- days_to_prod, winner_commits); t7/t30/t60/t90 = reinforcement readouts
-- recorded manually (`retro.py record`).
-- ==========================================================================
CREATE TABLE IF NOT EXISTS outcomes (
  id INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  milestone TEXT NOT NULL
    CHECK (milestone IN ('t7','t30','t60','t90','ship')),
  metric TEXT NOT NULL,
  value REAL,
  unit TEXT,
  evidence_url TEXT,
  notes TEXT,
  recorded_by TEXT NOT NULL,
  recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_outcomes_project ON outcomes(project_id, milestone);

-- ==========================================================================
-- ai_usage (audit N16 — cost visibility, no hard limit)
-- Snapshot of Claude Code token usage per variant x model, read from the
-- session transcripts (~/.claude/projects/<escaped-worktree>/*.jsonl) on the
-- machine that ran `tool/cli/ai_usage.py --record`. One row per
-- (project, variant, model); a newer snapshot replaces the older one.
-- est_usd is NULL unless a local price list is configured
-- (tool/templates/README-ai-usage.md).
-- ==========================================================================
CREATE TABLE IF NOT EXISTS ai_usage (
  id INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  variant TEXT NOT NULL,
  model TEXT NOT NULL,
  sessions INTEGER NOT NULL DEFAULT 0,
  messages INTEGER NOT NULL DEFAULT 0,
  input_tokens INTEGER NOT NULL DEFAULT 0,
  output_tokens INTEGER NOT NULL DEFAULT 0,
  cache_creation_tokens INTEGER NOT NULL DEFAULT 0,
  cache_read_tokens INTEGER NOT NULL DEFAULT 0,
  est_usd REAL,
  measured_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  source TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_ai_usage_snapshot ON ai_usage(project_id, variant, model);

-- ==========================================================================
-- design_rationale (ADR-0027 bod 3): věty „proč“ k návrhu vítěze → SHIP.md
-- ==========================================================================
CREATE TABLE IF NOT EXISTS design_rationale (
  id INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  what TEXT NOT NULL,
  why TEXT NOT NULL,
  added_by TEXT,
  added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_design_rationale_project ON design_rationale(project_id);

-- ==========================================================================
-- explain_back (ADR-0027 body 1, 2, 5): kdo vítěze vysvětlil zpět, co změnil
-- ručně a jak dlouho to trvalo. Doporučený krok, Ship ho neblokuje.
-- ==========================================================================
CREATE TABLE IF NOT EXISTS explain_back (
  id INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  explained_by TEXT NOT NULL,
  change_md TEXT NOT NULL,
  minutes INTEGER NOT NULL CHECK (minutes > 0),
  note TEXT,
  recorded_by TEXT,
  recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_explain_back_project ON explain_back(project_id);

-- ==========================================================================
-- standard_deviation: kde vítěz vědomě odchází od firemního standardu
-- (.pflanzer/STANDARD.md, tool/cli/standard.py) → SHIP.md
-- ==========================================================================
CREATE TABLE IF NOT EXISTS standard_deviation (
  id INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  part TEXT NOT NULL CHECK (part IN ('kod', 'design', 'pozadavky', 'hotovy-pr')),
  text TEXT NOT NULL,
  added_by TEXT,
  added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_standard_deviation_project ON standard_deviation(project_id);
