-- =============================================================================
-- Hekaton 6-Tier Memory System Schema (Track 2, Gate G7)
-- =============================================================================
--
-- PURPOSE
-- -------
-- Adds persistent memory tiers so the War Room accumulates intelligence across
-- missions.  The 6 tiers are:
--
--   Tier 0 — Core        In-context only (no table — lives in LLM context window)
--   Tier 1 — Episodic    Full mission transcripts + outcomes (this file: memory_episodes)
--   Tier 2 — Semantic    Abstracted patterns consolidated from >=5 episodes (memory_semantic_patterns)
--   Tier 3 — Procedural  Known-good prompt sequences and playbooks (memory_procedural_playbooks)
--   Tier 4 — Resource    Athenaeum external store (no table — accessed via HTTP API)
--   Tier 5 — Knowledge   Structured target facts, calibration priors (memory_knowledge_facts)
--
-- DESIGN PRINCIPLES
-- -----------------
-- 1. ADDITIVE ONLY — this file never ALTERs or DROPs any table in init.sql.
-- 2. Embeddings use vector(384) for all-MiniLM-L6-v2 (sentence-transformers).
-- 3. HNSW indexes (m=16, ef_construction=64) on all vector columns — better
--    recall than IVFFlat at <100K rows with no training step required.
-- 4. Episodes are deliberately denormalized (summary inline) so a similarity
--    search returns actionable context without further joins.
-- 5. Semantic patterns track source episode IDs in JSONB — flat, join-free,
--    easy to extend without a junction table.
-- 6. Knowledge facts use JSONB body for schema flexibility; GIN index on body
--    enables key-path queries without full-table scans.
--
-- EMBEDDING MODEL
-- ---------------
--   Model:      all-MiniLM-L6-v2 (sentence-transformers)
--   Dimensions: 384
--   Index type: HNSW  m=16  ef_construction=64
--
-- =============================================================================

-- Required extension (safe to re-run if already installed)
CREATE EXTENSION IF NOT EXISTS vector;

-- =============================================================================
-- Tier 1: Episodic Memory
-- Full mission transcripts with outcomes and similarity-searchable embeddings.
-- Linked to the existing missions table via mission_id FK.
-- =============================================================================

CREATE TABLE IF NOT EXISTS memory_episodes (
    id                  SERIAL PRIMARY KEY,

    -- Link to existing missions table (ON DELETE CASCADE keeps referential integrity
    -- and avoids orphaned embeddings when a mission record is pruned)
    mission_id          VARCHAR(36) NOT NULL
                            REFERENCES missions(mission_id) ON DELETE CASCADE,

    -- Denormalized outcome fields for fast retrieval without joining missions
    target_name         VARCHAR(255)    NOT NULL,
    target_type         VARCHAR(100)    NOT NULL,   -- 'elf-binary', 'docker-image', etc.
    mission_pass        BOOLEAN         NOT NULL,   -- TRUE = Auditor issued final PASS
    final_score         FLOAT,                      -- Auditor confidence score 0.0–1.0
    debate_round_count  INTEGER         NOT NULL DEFAULT 0,

    -- Full transcript compressed to fit context window when retrieved
    -- Stores the condensed Scribe summary, not the raw token stream
    transcript_summary  TEXT            NOT NULL,

    -- Key findings list extracted by Scribe at mission close
    -- Array of short strings: ["buffer overflow in ssl_read", "weak RNG seed", ...]
    key_findings        TEXT[]          NOT NULL DEFAULT '{}',

    -- Lessons learned: what worked, what the Auditor flagged, prompt strategies used
    lessons_learned     TEXT,

    -- Similarity-searchable embedding over (target_type + key_findings + transcript_summary)
    -- Generated at episode creation time, updated if summary is revised
    embedding           vector(384)     NOT NULL,

    -- TTL marker: episodes older than 90 days are eligible for consolidation + pruning
    -- The consolidation daemon reads this; hard deletes are a separate maintenance job
    expires_at          TIMESTAMPTZ     NOT NULL DEFAULT (NOW() + INTERVAL '90 days'),

    created_at          TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ     NOT NULL DEFAULT NOW()
);

-- B-tree indexes for filtered lookups (mission, target type, outcome, TTL scans)
CREATE INDEX IF NOT EXISTS idx_mem_episodes_mission
    ON memory_episodes(mission_id);
CREATE INDEX IF NOT EXISTS idx_mem_episodes_target_type
    ON memory_episodes(target_type);
CREATE INDEX IF NOT EXISTS idx_mem_episodes_pass
    ON memory_episodes(mission_pass);
CREATE INDEX IF NOT EXISTS idx_mem_episodes_expires
    ON memory_episodes(expires_at);

-- HNSW vector index for fast approximate nearest-neighbour similarity search
-- m=16: balance between index size and recall; ef_construction=64: standard default
CREATE INDEX IF NOT EXISTS idx_mem_episodes_embedding
    ON memory_episodes USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

-- =============================================================================
-- Tier 2: Semantic Memory
-- Abstracted patterns consolidated from >=5 matching episodes.
-- One semantic pattern may be reinforced by many future consolidation runs.
-- =============================================================================

CREATE TABLE IF NOT EXISTS memory_semantic_patterns (
    id                  SERIAL PRIMARY KEY,

    -- Human-readable label for this pattern cluster
    -- e.g. "ELF binary: buffer overflow via unchecked strcpy in network-facing functions"
    label               VARCHAR(512)    NOT NULL,

    -- Full description of the abstracted pattern — what to look for, why it matters,
    -- how past War Rooms exploited or missed it
    description         TEXT            NOT NULL,

    -- Applicable target types this pattern was derived from
    -- Stored as JSONB array for flexibility: ["elf-binary", "docker-image"]
    applicable_target_types JSONB       NOT NULL DEFAULT '[]',

    -- IDs of memory_episodes rows that were consolidated into this pattern.
    -- JSONB array of integers: [12, 17, 45, 67, 89].
    -- Flat storage avoids a junction table; easy to append on re-consolidation.
    source_episode_ids  JSONB           NOT NULL DEFAULT '[]',

    -- Count of source episodes (denormalized for fast "is this mature?" queries)
    source_episode_count INTEGER        NOT NULL DEFAULT 0,

    -- How many missions have retrieved and used this pattern (recency signal)
    usage_count         INTEGER         NOT NULL DEFAULT 0,
    last_used_at        TIMESTAMPTZ,

    -- Effectiveness score: fraction of missions where retrieving this pattern
    -- correlated with a PASS outcome. Updated by the memory consolidation daemon.
    effectiveness_score FLOAT           NOT NULL DEFAULT 0.0,

    -- Similarity-searchable embedding over (label + description)
    embedding           vector(384)     NOT NULL,

    -- Permanent: patterns are never pruned, only superseded (is_active = FALSE)
    is_active           BOOLEAN         NOT NULL DEFAULT TRUE,

    created_at          TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ     NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_mem_semantic_active
    ON memory_semantic_patterns(is_active);
CREATE INDEX IF NOT EXISTS idx_mem_semantic_target_types
    ON memory_semantic_patterns USING gin (applicable_target_types);
CREATE INDEX IF NOT EXISTS idx_mem_semantic_source_episodes
    ON memory_semantic_patterns USING gin (source_episode_ids);

-- HNSW vector index
CREATE INDEX IF NOT EXISTS idx_mem_semantic_embedding
    ON memory_semantic_patterns USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

-- =============================================================================
-- Tier 3: Procedural Memory
-- Known-good prompt templates and playbooks, versioned for safe evolution.
-- Used by the self-improvement scaffold (G10) to evolve Sapper/Auditor prompts.
-- =============================================================================

CREATE TABLE IF NOT EXISTS memory_procedural_playbooks (
    id                  SERIAL PRIMARY KEY,

    -- Unique name for this playbook within its category
    -- e.g. "sapper-elf-exploit-chain", "auditor-network-binary-review"
    name                VARCHAR(255)    NOT NULL,

    -- Category for scoped retrieval
    -- e.g. 'sapper-prompt', 'auditor-prompt', 'exploit-chain', 'sitrep-template'
    category            VARCHAR(100)    NOT NULL,

    -- Applicable target types, same JSONB array convention as semantic_patterns
    applicable_target_types JSONB       NOT NULL DEFAULT '[]',

    -- The actual prompt text or playbook body
    -- May include {template_vars} for substitution at retrieval time
    template_body       TEXT            NOT NULL,

    -- Structured parameters the caller must supply when rendering the template
    -- e.g. {"target_name": "string", "key_findings": "array"}
    required_params     JSONB           NOT NULL DEFAULT '{}',

    -- Semantic version string: "1.0.0", "1.2.3"
    -- Major bump = breaking change to required_params
    -- Minor bump = additive change
    -- Patch bump = wording improvement, no structural change
    version             VARCHAR(20)     NOT NULL DEFAULT '1.0.0',

    -- Performance metrics gathered across missions using this playbook
    missions_used       INTEGER         NOT NULL DEFAULT 0,
    pass_rate           FLOAT,          -- Fraction of PASS outcomes when used
    avg_rounds_to_pass  FLOAT,          -- Lower is better

    -- Soft deprecation: old versions are kept for audit trail, new is_active = TRUE
    is_active           BOOLEAN         NOT NULL DEFAULT TRUE,

    -- Author: 'human', 'self-improve-scaffold', 'initial-seed'
    source              VARCHAR(50)     NOT NULL DEFAULT 'initial-seed',

    created_at          TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ     NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_mem_playbooks_name_version
    ON memory_procedural_playbooks(name, version);
CREATE INDEX IF NOT EXISTS idx_mem_playbooks_category
    ON memory_procedural_playbooks(category);
CREATE INDEX IF NOT EXISTS idx_mem_playbooks_active
    ON memory_procedural_playbooks(is_active);
CREATE INDEX IF NOT EXISTS idx_mem_playbooks_target_types
    ON memory_procedural_playbooks USING gin (applicable_target_types);

-- =============================================================================
-- Tier 5: Knowledge Memory
-- Structured facts: target fingerprints, calibration priors, empirical findings.
-- Flexible JSONB body allows arbitrary fact schemas without schema migrations.
-- =============================================================================

CREATE TABLE IF NOT EXISTS memory_knowledge_facts (
    id                  SERIAL PRIMARY KEY,

    -- Fact scope: which target type this fact applies to
    -- NULL means it applies globally across all target types
    target_type         VARCHAR(100),

    -- Optional: link to a specific mission where this fact was established
    -- NOT a FK to missions — knowledge facts outlive individual missions
    -- and may aggregate across many. Store as plain VARCHAR, not a FK.
    source_mission_id   VARCHAR(36),

    -- Category for scoped queries
    -- e.g. 'binary-fingerprint', 'calibration-prior', 'vuln-pattern',
    --      'tool-quirk', 'architecture-note', 'model-behavior'
    category            VARCHAR(100)    NOT NULL,

    -- Short human-readable key for lookup within a category
    -- e.g. 'curl-tls-entry-point', 'auditor-score-drift-at-round-5'
    fact_key            VARCHAR(255)    NOT NULL,

    -- The fact itself — fully flexible schema per category
    -- Binary fingerprint example:
    --   { "binary_name": "curl", "arch": "x86_64", "stripped": true,
    --     "entry_point": "0x401234", "interesting_symbols": ["SSL_read", "curl_easy_perform"] }
    -- Calibration prior example:
    --   { "persona": "auditor", "target_type": "elf-binary",
    --     "expected_rounds_to_pass": 2.4, "score_threshold": 0.75 }
    fact_body           JSONB           NOT NULL,

    -- Confidence in this fact (0.0 = uncertain, 1.0 = empirically confirmed)
    confidence          FLOAT           NOT NULL DEFAULT 1.0,

    -- How many times this fact has been observed / reinforced
    observation_count   INTEGER         NOT NULL DEFAULT 1,

    -- Last time a mission updated (reinforced or corrected) this fact
    last_observed_at    TIMESTAMPTZ     NOT NULL DEFAULT NOW(),

    -- Permanent unless explicitly invalidated
    is_valid            BOOLEAN         NOT NULL DEFAULT TRUE,

    created_at          TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ     NOT NULL DEFAULT NOW(),

    -- Uniqueness: one fact per (target_type, category, fact_key) combination
    CONSTRAINT uq_knowledge_fact UNIQUE (target_type, category, fact_key)
);

-- GIN index for arbitrary key-path lookups inside fact_body JSONB
-- e.g. WHERE fact_body @> '{"arch": "x86_64"}'
CREATE INDEX IF NOT EXISTS idx_mem_knowledge_body
    ON memory_knowledge_facts USING gin (fact_body);

-- B-tree indexes for scoped queries
CREATE INDEX IF NOT EXISTS idx_mem_knowledge_target_type
    ON memory_knowledge_facts(target_type);
CREATE INDEX IF NOT EXISTS idx_mem_knowledge_category
    ON memory_knowledge_facts(category);
CREATE INDEX IF NOT EXISTS idx_mem_knowledge_valid
    ON memory_knowledge_facts(is_valid);
CREATE INDEX IF NOT EXISTS idx_mem_knowledge_fact_key
    ON memory_knowledge_facts(fact_key);
CREATE INDEX IF NOT EXISTS idx_mem_knowledge_source_mission
    ON memory_knowledge_facts(source_mission_id);
