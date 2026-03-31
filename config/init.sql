-- Hekaton Mission Tracking Schema

CREATE TABLE IF NOT EXISTS missions (
    id SERIAL PRIMARY KEY,
    mission_id VARCHAR(36) UNIQUE NOT NULL,
    target VARCHAR(255) NOT NULL,
    mode VARCHAR(20) NOT NULL,
    phase VARCHAR(20) NOT NULL DEFAULT 'packing',
    formations TEXT[] NOT NULL DEFAULT '{}',
    deploy_to VARCHAR(255),
    config JSONB DEFAULT '{}',
    started_at TIMESTAMPTZ DEFAULT NOW(),
    completed_at TIMESTAMPTZ,
    runtime_seconds INTEGER,
    success BOOLEAN,
    autonomy_level INTEGER DEFAULT 0,
    debate_rounds_count INTEGER DEFAULT 0,
    final_auditor_score FLOAT,
    target_type VARCHAR(100)
);

CREATE TABLE IF NOT EXISTS sitreps (
    id SERIAL PRIMARY KEY,
    mission_id VARCHAR(36) REFERENCES missions(mission_id) ON DELETE CASCADE,
    received_at TIMESTAMPTZ DEFAULT NOW(),
    findings_count INTEGER NOT NULL DEFAULT 0,
    nodes_scanned BIGINT,
    flags_raised INTEGER,
    findings_confirmed INTEGER,
    payload JSONB NOT NULL,
    encrypted_blob BYTEA
);

CREATE TABLE IF NOT EXISTS findings (
    id SERIAL PRIMARY KEY,
    mission_id VARCHAR(36) REFERENCES missions(mission_id) ON DELETE CASCADE,
    sitrep_id INTEGER REFERENCES sitreps(id) ON DELETE CASCADE,
    node_id BIGINT NOT NULL,
    description TEXT NOT NULL,
    confidence FLOAT NOT NULL,
    severity VARCHAR(10) NOT NULL,
    anomaly_type VARCHAR(50),
    evidence_path BIGINT[] DEFAULT '{}',
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX idx_findings_mission ON findings(mission_id);
CREATE INDEX idx_findings_severity ON findings(severity);
CREATE INDEX idx_sitreps_mission ON sitreps(mission_id);

-- Debate round tracking (individual LLM turns within a mission)
CREATE TABLE IF NOT EXISTS debate_rounds (
    id SERIAL PRIMARY KEY,
    mission_id VARCHAR(36) REFERENCES missions(mission_id) ON DELETE CASCADE,
    round_number INTEGER NOT NULL,
    persona VARCHAR(20) NOT NULL,  -- 'architect', 'sapper', 'auditor', 'scribe'
    content TEXT NOT NULL,
    verdict VARCHAR(10),           -- 'PASS', 'FAIL', NULL (non-auditor rounds)
    score FLOAT,                   -- Auditor confidence score (0.0-1.0)
    token_count INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER,            -- Response time from vLLM
    model_id VARCHAR(255),         -- HF model repo used
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX idx_debate_rounds_mission ON debate_rounds(mission_id);
CREATE INDEX idx_debate_rounds_persona ON debate_rounds(persona);

-- Autonomy level tracking per target type
CREATE TABLE IF NOT EXISTS autonomy_state (
    id SERIAL PRIMARY KEY,
    target_type VARCHAR(100) UNIQUE NOT NULL,  -- e.g., 'elf-binary', 'docker-image'
    autonomy_level INTEGER NOT NULL DEFAULT 0,  -- A0=0, A1=1, A2=2, A3=3, A4=4
    total_missions INTEGER NOT NULL DEFAULT 0,
    successful_missions INTEGER NOT NULL DEFAULT 0,
    avg_auditor_score FLOAT DEFAULT 0.0,
    avg_fpr FLOAT DEFAULT 1.0,                 -- False positive rate
    last_mission_id VARCHAR(36),
    last_updated TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX idx_autonomy_target_type ON autonomy_state(target_type);

-- Mission queue tracking (multi-mission pipelining)
CREATE TABLE IF NOT EXISTS mission_queue (
    id SERIAL PRIMARY KEY,
    mission_id VARCHAR(36) UNIQUE NOT NULL,
    target_name VARCHAR(255) NOT NULL,
    target_type VARCHAR(100) NOT NULL,
    priority INTEGER NOT NULL DEFAULT 0,
    status VARCHAR(20) NOT NULL DEFAULT 'queued',  -- queued, running, completed, failed
    queued_at TIMESTAMPTZ DEFAULT NOW(),
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    worker_id VARCHAR(50),  -- which async task is processing this
    error_message TEXT
);

CREATE INDEX idx_mission_queue_status ON mission_queue(status);

-- Endurance run checkpoints
CREATE TABLE IF NOT EXISTS endurance_checkpoints (
    id SERIAL PRIMARY KEY,
    run_id VARCHAR(36) NOT NULL,
    checkpoint_number INTEGER NOT NULL,
    timestamp TIMESTAMPTZ DEFAULT NOW(),
    missions_completed INTEGER NOT NULL DEFAULT 0,
    missions_failed INTEGER NOT NULL DEFAULT 0,
    hbm3e_used_gb FLOAT,
    gpu_util_pct FLOAT,
    gpu_temp_c FLOAT,
    active_missions INTEGER NOT NULL DEFAULT 0,
    avg_sitrep_quality FLOAT,
    avg_debate_latency_ms FLOAT,
    metrics_snapshot JSONB DEFAULT '{}'
);

CREATE INDEX idx_endurance_run ON endurance_checkpoints(run_id);

-- SITREP quality scores (for scorer module)
CREATE TABLE IF NOT EXISTS sitrep_scores (
    id SERIAL PRIMARY KEY,
    mission_id VARCHAR(36) REFERENCES missions(mission_id) ON DELETE CASCADE,
    overall_score FLOAT NOT NULL,
    grounding_score FLOAT,      -- references real symbols?
    completeness_score FLOAT,   -- covers all target areas?
    specificity_score FLOAT,    -- specific vs generic claims?
    consistency_score FLOAT,    -- internally consistent?
    scored_at TIMESTAMPTZ DEFAULT NOW(),
    scorer_version VARCHAR(20) DEFAULT '1.0'
);

CREATE INDEX idx_sitrep_scores_mission ON sitrep_scores(mission_id);

-- =============================================================================
-- 6-Tier Memory System (Track 2, Gate G7)
-- See config/memory_schema.sql for full design documentation.
-- Tiers: Core (in-context), Episodic, Semantic, Procedural, Resource (Athenaeum), Knowledge
-- =============================================================================

CREATE EXTENSION IF NOT EXISTS vector;

-- Tier 1: Episodic Memory
CREATE TABLE IF NOT EXISTS memory_episodes (
    id                  SERIAL PRIMARY KEY,
    mission_id          VARCHAR(36) NOT NULL
                            REFERENCES missions(mission_id) ON DELETE CASCADE,
    target_name         VARCHAR(255)    NOT NULL,
    target_type         VARCHAR(100)    NOT NULL,
    mission_pass        BOOLEAN         NOT NULL,
    final_score         FLOAT,
    debate_round_count  INTEGER         NOT NULL DEFAULT 0,
    transcript_summary  TEXT            NOT NULL,
    key_findings        TEXT[]          NOT NULL DEFAULT '{}',
    lessons_learned     TEXT,
    embedding           vector(384)     NOT NULL,
    expires_at          TIMESTAMPTZ     NOT NULL DEFAULT (NOW() + INTERVAL '90 days'),
    created_at          TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ     NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_mem_episodes_mission ON memory_episodes(mission_id);
CREATE INDEX IF NOT EXISTS idx_mem_episodes_target_type ON memory_episodes(target_type);
CREATE INDEX IF NOT EXISTS idx_mem_episodes_pass ON memory_episodes(mission_pass);
CREATE INDEX IF NOT EXISTS idx_mem_episodes_expires ON memory_episodes(expires_at);
CREATE INDEX IF NOT EXISTS idx_mem_episodes_embedding
    ON memory_episodes USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

-- Tier 2: Semantic Memory
CREATE TABLE IF NOT EXISTS memory_semantic_patterns (
    id                      SERIAL PRIMARY KEY,
    label                   VARCHAR(512)    NOT NULL,
    description             TEXT            NOT NULL,
    applicable_target_types JSONB           NOT NULL DEFAULT '[]',
    source_episode_ids      JSONB           NOT NULL DEFAULT '[]',
    source_episode_count    INTEGER         NOT NULL DEFAULT 0,
    usage_count             INTEGER         NOT NULL DEFAULT 0,
    last_used_at            TIMESTAMPTZ,
    effectiveness_score     FLOAT           NOT NULL DEFAULT 0.0,
    embedding               vector(384)     NOT NULL,
    is_active               BOOLEAN         NOT NULL DEFAULT TRUE,
    created_at              TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_semantic_label UNIQUE (label)
);

CREATE INDEX IF NOT EXISTS idx_mem_semantic_active ON memory_semantic_patterns(is_active);
CREATE INDEX IF NOT EXISTS idx_mem_semantic_target_types
    ON memory_semantic_patterns USING gin (applicable_target_types);
CREATE INDEX IF NOT EXISTS idx_mem_semantic_embedding
    ON memory_semantic_patterns USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

-- Tier 3: Procedural Memory
CREATE TABLE IF NOT EXISTS memory_procedural_playbooks (
    id                      SERIAL PRIMARY KEY,
    name                    VARCHAR(255)    NOT NULL,
    category                VARCHAR(100)    NOT NULL,
    applicable_target_types JSONB           NOT NULL DEFAULT '[]',
    template_body           TEXT            NOT NULL,
    required_params         JSONB           NOT NULL DEFAULT '{}',
    version                 VARCHAR(20)     NOT NULL DEFAULT '1.0.0',
    missions_used           INTEGER         NOT NULL DEFAULT 0,
    pass_rate               FLOAT,
    avg_rounds_to_pass      FLOAT,
    is_active               BOOLEAN         NOT NULL DEFAULT TRUE,
    source                  VARCHAR(50)     NOT NULL DEFAULT 'initial-seed',
    created_at              TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ     NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_mem_playbooks_name_version
    ON memory_procedural_playbooks(name, version);
CREATE INDEX IF NOT EXISTS idx_mem_playbooks_category
    ON memory_procedural_playbooks(category);
CREATE INDEX IF NOT EXISTS idx_mem_playbooks_active
    ON memory_procedural_playbooks(is_active);

-- Tier 5: Knowledge Memory
CREATE TABLE IF NOT EXISTS memory_knowledge_facts (
    id                  SERIAL PRIMARY KEY,
    target_type         VARCHAR(100),
    source_mission_id   VARCHAR(36),
    category            VARCHAR(100)    NOT NULL,
    fact_key            VARCHAR(255)    NOT NULL,
    fact_body           JSONB           NOT NULL,
    confidence          FLOAT           NOT NULL DEFAULT 1.0,
    observation_count   INTEGER         NOT NULL DEFAULT 1,
    last_observed_at    TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    is_valid            BOOLEAN         NOT NULL DEFAULT TRUE,
    created_at          TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_knowledge_fact UNIQUE (target_type, category, fact_key),
    CONSTRAINT fk_knowledge_source_mission FOREIGN KEY (source_mission_id) REFERENCES missions(mission_id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_mem_knowledge_body
    ON memory_knowledge_facts USING gin (fact_body);
CREATE INDEX IF NOT EXISTS idx_mem_knowledge_target_type
    ON memory_knowledge_facts(target_type);
CREATE INDEX IF NOT EXISTS idx_mem_knowledge_category
    ON memory_knowledge_facts(category);
CREATE INDEX IF NOT EXISTS idx_mem_knowledge_valid
    ON memory_knowledge_facts(is_valid);

-- =============================================================================
-- Observability Layer (Sprint 22)
-- Audit log with hash-chain integrity + mission cost persistence
-- =============================================================================

-- Immutable audit log with hash-chain
CREATE TABLE IF NOT EXISTS audit_log (
    id              BIGSERIAL PRIMARY KEY,
    event_type      VARCHAR(50) NOT NULL,
    mission_id      VARCHAR(36),
    actor           VARCHAR(100) NOT NULL DEFAULT 'system',
    details         JSONB NOT NULL DEFAULT '{}',
    event_hash      BYTEA,
    previous_hash   BYTEA,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_audit_event_type ON audit_log(event_type);
CREATE INDEX IF NOT EXISTS idx_audit_mission ON audit_log(mission_id);
CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_log(created_at);

-- Mission cost records (persisted from CostTracker)
CREATE TABLE IF NOT EXISTS mission_costs (
    id                  SERIAL PRIMARY KEY,
    mission_id          VARCHAR(36),
    persona             VARCHAR(20) NOT NULL,
    provider            VARCHAR(20) NOT NULL,
    model_id            VARCHAR(255) NOT NULL,
    prompt_tokens       INTEGER NOT NULL DEFAULT 0,
    completion_tokens   INTEGER NOT NULL DEFAULT 0,
    cost_usd            FLOAT NOT NULL DEFAULT 0.0,
    baseline_cost_usd   FLOAT NOT NULL DEFAULT 0.0,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT fk_mission_costs_mission FOREIGN KEY (mission_id) REFERENCES missions(mission_id) ON DELETE SET NULL,
    CONSTRAINT uq_mission_costs_dedup UNIQUE (mission_id, persona, created_at)
);

CREATE INDEX IF NOT EXISTS idx_mission_costs_mission ON mission_costs(mission_id);
CREATE INDEX IF NOT EXISTS idx_mission_costs_persona ON mission_costs(persona);

-- Prompt versions (G10 self-improvement — moved here for unified schema)
CREATE TABLE IF NOT EXISTS prompt_versions (
    id                  SERIAL PRIMARY KEY,
    persona             VARCHAR(20) NOT NULL,
    version             INTEGER NOT NULL,
    prompt_text         TEXT NOT NULL,
    prompt_hash         VARCHAR(64) NOT NULL,
    parent_version      INTEGER,
    mutation_strategy   VARCHAR(50),
    mutation_reason     TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    promoted_at         TIMESTAMPTZ,
    retired_at          TIMESTAMPTZ,
    staging_pass_rate   FLOAT,
    staging_missions    INTEGER NOT NULL DEFAULT 0,
    production_pass_rate FLOAT,
    production_missions INTEGER NOT NULL DEFAULT 0,
    status              VARCHAR(20) NOT NULL DEFAULT 'staging',
    CONSTRAINT uq_persona_version UNIQUE (persona, version)
);

CREATE INDEX IF NOT EXISTS idx_prompt_versions_persona ON prompt_versions(persona);
CREATE INDEX IF NOT EXISTS idx_prompt_versions_status ON prompt_versions(status);

-- =============================================================================
-- Tier 6: Project Memory (Track 3, Phase 4 — Gate G14)
-- Persistent context across missions within the same project.
-- Tracks file manifests, dependency graphs, architectural decisions,
-- and test coverage maps. Enables multi-session project construction.
-- =============================================================================

-- Project registry: top-level project tracking
CREATE TABLE IF NOT EXISTS projects (
    id              SERIAL PRIMARY KEY,
    project_id      VARCHAR(100) UNIQUE NOT NULL,  -- e.g., "flask-jwt-api"
    name            VARCHAR(255) NOT NULL,
    language        VARCHAR(50) NOT NULL DEFAULT 'python',
    description     TEXT,
    status          VARCHAR(20) NOT NULL DEFAULT 'active',  -- active, completed, abandoned
    task_count      INTEGER NOT NULL DEFAULT 0,
    pass_count      INTEGER NOT NULL DEFAULT 0,
    total_rounds    INTEGER NOT NULL DEFAULT 0,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Project files: file manifest with metadata
CREATE TABLE IF NOT EXISTS project_files (
    id              SERIAL PRIMARY KEY,
    project_id      VARCHAR(100) NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    file_path       VARCHAR(500) NOT NULL,
    file_type       VARCHAR(50),         -- 'source', 'test', 'config', 'docs'
    language        VARCHAR(50),         -- 'python', 'javascript', 'yaml', etc.
    line_count      INTEGER,
    content_hash    VARCHAR(64),         -- SHA-256 of latest content
    last_mission_id VARCHAR(36),         -- mission that last modified this file
    is_load_bearing BOOLEAN NOT NULL DEFAULT FALSE,  -- annotated by Auditor/human
    load_bearing_reason TEXT,            -- why this file is critical
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_project_file UNIQUE (project_id, file_path)
);

CREATE INDEX IF NOT EXISTS idx_project_files_project ON project_files(project_id);
CREATE INDEX IF NOT EXISTS idx_project_files_type ON project_files(file_type);
CREATE INDEX IF NOT EXISTS idx_project_files_load_bearing ON project_files(is_load_bearing);

-- File dependencies: import/require graph edges
CREATE TABLE IF NOT EXISTS file_dependencies (
    id              SERIAL PRIMARY KEY,
    project_id      VARCHAR(100) NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    source_file     VARCHAR(500) NOT NULL,  -- the file that imports
    target_file     VARCHAR(500) NOT NULL,  -- the file being imported
    dependency_type VARCHAR(50) NOT NULL DEFAULT 'import',  -- 'import', 'require', 'include', 'extends'
    import_name     VARCHAR(255),           -- e.g., "flask", "React", "os.path"
    is_external     BOOLEAN NOT NULL DEFAULT FALSE,  -- stdlib/pip vs project-internal
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_file_dep UNIQUE (project_id, source_file, target_file, import_name)
);

CREATE INDEX IF NOT EXISTS idx_file_deps_project ON file_dependencies(project_id);
CREATE INDEX IF NOT EXISTS idx_file_deps_source ON file_dependencies(source_file);
CREATE INDEX IF NOT EXISTS idx_file_deps_target ON file_dependencies(target_file);

-- Decision log: architectural decisions with rationale
CREATE TABLE IF NOT EXISTS decision_log (
    id              SERIAL PRIMARY KEY,
    project_id      VARCHAR(100) NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    mission_id      VARCHAR(36),
    decision_type   VARCHAR(50) NOT NULL,  -- 'architecture', 'library', 'pattern', 'refactor', 'tradeoff'
    persona         VARCHAR(20) NOT NULL,  -- who made the decision
    decision        TEXT NOT NULL,          -- what was decided
    rationale       TEXT,                   -- why (from Architect reasoning or Auditor feedback)
    alternatives    TEXT[],                 -- options that were considered
    context         TEXT,                   -- what prompted this decision
    round_number    INTEGER,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_decisions_project ON decision_log(project_id);
CREATE INDEX IF NOT EXISTS idx_decisions_type ON decision_log(decision_type);
CREATE INDEX IF NOT EXISTS idx_decisions_mission ON decision_log(mission_id);

-- Test coverage map: which tests cover which source files/functions
CREATE TABLE IF NOT EXISTS test_coverage_map (
    id              SERIAL PRIMARY KEY,
    project_id      VARCHAR(100) NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    test_file       VARCHAR(500) NOT NULL,
    source_file     VARCHAR(500) NOT NULL,
    function_name   VARCHAR(255),           -- specific function tested (if extractable)
    test_count      INTEGER NOT NULL DEFAULT 1,
    pass_count      INTEGER NOT NULL DEFAULT 0,
    fail_count      INTEGER NOT NULL DEFAULT 0,
    last_mission_id VARCHAR(36),
    last_run_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_test_coverage UNIQUE (project_id, test_file, source_file, function_name)
);

CREATE INDEX IF NOT EXISTS idx_test_coverage_project ON test_coverage_map(project_id);
CREATE INDEX IF NOT EXISTS idx_test_coverage_source ON test_coverage_map(source_file);
