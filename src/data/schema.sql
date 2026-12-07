-- =============================================================================
-- RAVEL — Contextual Memory Schema (SQLite 3.37+ / STRICT tables)
-- Source of truth: SPEC.md Sections 4–6 and src/domain/models.py
--
-- Design rules encoded here:
--   * 12 STRICT tables, 21 foreign keys.
--   * Only valid STRICT types are used: INTEGER, REAL, TEXT, BLOB.
--   * All timestamps are ISO-8601 UTC strings: YYYY-MM-DDTHH:MM:SSZ.
--   * NULL vs 0.0 is preserved for all uncertainty/offset columns
--     (NULL = unknown, 0.0 = known exact value).
--   * review_decision and change_record are append-only.
--   * No foreign key may link records across different projects.
--
-- Note: SQLite CHECK constraints treat NULL as "not a violation", so nullable
-- columns remain expressible without weakening the guards below.
-- =============================================================================

PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

-- -----------------------------------------------------------------------------
-- 1. project
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS project (
    project_id  TEXT NOT NULL PRIMARY KEY,
    name        TEXT NOT NULL,
    settings    TEXT NOT NULL,                       -- opaque serialized settings
    created_at  TEXT NOT NULL
        CHECK (created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z')
) STRICT;

-- -----------------------------------------------------------------------------
-- 2. camera
--    FK 1: project_id -> project
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS camera (
    camera_id     TEXT NOT NULL PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES project (project_id) ON DELETE RESTRICT,
    camera_name   TEXT NOT NULL,
    location      TEXT NOT NULL,
    coverage_info TEXT NOT NULL
) STRICT;

-- -----------------------------------------------------------------------------
-- 3. synchronization_group
--    FK 2: project_id -> project
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS synchronization_group (
    sync_group_id       TEXT NOT NULL PRIMARY KEY,
    project_id          TEXT NOT NULL REFERENCES project (project_id) ON DELETE RESTRICT,
    group_name          TEXT NOT NULL,
    time_reference_basis TEXT NOT NULL,
    sync_source         TEXT NOT NULL,
    sync_status         TEXT NOT NULL
        CHECK (sync_status IN ('SYNCHRONIZED', 'ESTIMATED_OFFSET'))
) STRICT;

-- -----------------------------------------------------------------------------
-- 4. video_recording
--    FK 3: project_id    -> project
--    FK 4: camera_id     -> camera              (nullable)
--    FK 5: sync_group_id -> synchronization_group (nullable)
--
--    Source video files are read-only; this table stores metadata only.
--    time_offset_seconds / offset_uncertainty_seconds keep NULL != 0.0.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS video_recording (
    recording_id               TEXT NOT NULL PRIMARY KEY,
    project_id                 TEXT NOT NULL REFERENCES project (project_id) ON DELETE RESTRICT,
    camera_id                  TEXT REFERENCES camera (camera_id) ON DELETE RESTRICT,
    sync_group_id              TEXT REFERENCES synchronization_group (sync_group_id) ON DELETE RESTRICT,
    time_offset_seconds        REAL,
    offset_uncertainty_seconds REAL
        CHECK (offset_uncertainty_seconds IS NULL OR offset_uncertainty_seconds >= 0.0),
    file_path                  TEXT NOT NULL,
    original_filename          TEXT NOT NULL,
    duration_seconds           REAL NOT NULL
        CHECK (duration_seconds >= 0.0),
    recorded_at                TEXT
        CHECK (recorded_at IS NULL OR recorded_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    time_precision             TEXT,
    file_hash                  TEXT
) STRICT;

-- -----------------------------------------------------------------------------
-- 5. processing_run
--    FK 6: project_id -> project
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS processing_run (
    processing_run_id TEXT NOT NULL PRIMARY KEY,
    project_id        TEXT NOT NULL REFERENCES project (project_id) ON DELETE RESTRICT,
    model_name        TEXT,
    model_version     TEXT,
    model_settings    TEXT,
    run_status        TEXT NOT NULL
        CHECK (run_status IN ('RUNNING', 'COMPLETED', 'COMPLETED_WITH_ERRORS', 'FAILED')),
    started_at        TEXT NOT NULL
        CHECK (started_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    completed_at      TEXT
        CHECK (completed_at IS NULL OR completed_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z')
) STRICT;

-- -----------------------------------------------------------------------------
-- 6. processing_run_recording
--    FK 7: processing_run_id -> processing_run
--    FK 8: recording_id      -> video_recording
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS processing_run_recording (
    processing_run_recording_id TEXT NOT NULL PRIMARY KEY,
    processing_run_id           TEXT NOT NULL REFERENCES processing_run (processing_run_id) ON DELETE RESTRICT,
    recording_id                TEXT NOT NULL REFERENCES video_recording (recording_id) ON DELETE RESTRICT,
    processing_status           TEXT NOT NULL
        CHECK (processing_status IN ('PENDING', 'RUNNING', 'COMPLETED', 'FAILED')),
    started_at                  TEXT NOT NULL
        CHECK (started_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    completed_at                TEXT
        CHECK (completed_at IS NULL OR completed_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    error_message               TEXT,
    UNIQUE (processing_run_id, recording_id)
) STRICT;

-- -----------------------------------------------------------------------------
-- 7. event_detection
--    FK  9: processing_run_recording_id -> processing_run_recording
--    FK 10: event_id                    -> event_record (nullable, SET NULL)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS event_detection (
    detection_id                TEXT NOT NULL PRIMARY KEY,
    processing_run_recording_id TEXT NOT NULL
        REFERENCES processing_run_recording (processing_run_recording_id) ON DELETE RESTRICT,
    event_id                    TEXT REFERENCES event_record (event_id) ON DELETE SET NULL,
    detected_class              TEXT NOT NULL,
    start_time                  REAL NOT NULL CHECK (start_time >= 0.0),
    end_time                    REAL NOT NULL CHECK (end_time >= start_time),
    confidence                  REAL NOT NULL CHECK (confidence >= 0.0 AND confidence <= 1.0)
) STRICT;

-- -----------------------------------------------------------------------------
-- 8. event_record
--    FK 11: recording_id -> video_recording
--
--    time_uncertainty semantics: 0.0 = exact, > 0.0 = margin, NULL = unknown.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS event_record (
    event_id         TEXT NOT NULL PRIMARY KEY,
    recording_id     TEXT NOT NULL REFERENCES video_recording (recording_id) ON DELETE RESTRICT,
    event_type       TEXT NOT NULL,
    description      TEXT,
    start_time       REAL NOT NULL CHECK (start_time >= 0.0),
    end_time         REAL NOT NULL CHECK (end_time >= start_time),
    time_uncertainty REAL CHECK (time_uncertainty IS NULL OR time_uncertainty >= 0.0),
    key_frame_number INTEGER CHECK (key_frame_number IS NULL OR key_frame_number >= 0),
    creation_method  TEXT NOT NULL
        CHECK (creation_method IN ('AUTOMATED', 'MANUAL_REFERENCE')),
    created_at       TEXT NOT NULL
        CHECK (created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z')
) STRICT;

-- -----------------------------------------------------------------------------
-- 9. event_relation
--    FK 12: source_event_id -> event_record
--    FK 13: target_event_id -> event_record
--
--    Uniqueness is directional per relation type; symmetric types are forced
--    into a canonical (source < target) orientation.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS event_relation (
    relation_id       TEXT NOT NULL PRIMARY KEY,
    source_event_id   TEXT NOT NULL REFERENCES event_record (event_id) ON DELETE RESTRICT,
    target_event_id   TEXT NOT NULL REFERENCES event_record (event_id) ON DELETE RESTRICT,
    relation_type     TEXT NOT NULL
        CHECK (relation_type IN ('SAME_INCIDENT', 'CONTEXT_RELATED', 'TEMP_BEFORE', 'TEMP_OVERLAP')),
    relation_status   TEXT NOT NULL
        CHECK (relation_status IN ('SUPPORTED', 'UNRESOLVED', 'UNSUPPORTED')),
    evaluation_reason TEXT NOT NULL,
    created_at        TEXT NOT NULL
        CHECK (created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    updated_at        TEXT NOT NULL
        CHECK (updated_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),

    CHECK (source_event_id != target_event_id),
    CHECK (
        relation_type NOT IN ('SAME_INCIDENT', 'CONTEXT_RELATED', 'TEMP_OVERLAP')
        OR source_event_id < target_event_id
    ),
    UNIQUE (source_event_id, target_event_id, relation_type)
) STRICT;

-- -----------------------------------------------------------------------------
-- 10. relation_evidence
--     FK 14: relation_id         -> event_relation
--     FK 15: source_recording_id -> video_recording (nullable)
--     FK 16: competing_event_id  -> event_record    (nullable)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS relation_evidence (
    evidence_id          TEXT NOT NULL PRIMARY KEY,
    relation_id          TEXT NOT NULL REFERENCES event_relation (relation_id) ON DELETE RESTRICT,
    evidence_type        TEXT NOT NULL
        CHECK (evidence_type IN ('VISUAL', 'TEMPORAL', 'SYNC_STATE', 'SPATIAL_COVERAGE', 'COMPETING_CANDIDATE')),
    evidence_role        TEXT NOT NULL
        CHECK (evidence_role IN ('SUPPORTING', 'CONTRADICTING', 'NEUTRAL')),
    source_recording_id  TEXT REFERENCES video_recording (recording_id) ON DELETE RESTRICT,
    ref_start_time       REAL CHECK (ref_start_time IS NULL OR ref_start_time >= 0.0),
    ref_end_time         REAL CHECK (ref_end_time IS NULL OR ref_end_time >= 0.0),
    ref_frame_number     INTEGER CHECK (ref_frame_number IS NULL OR ref_frame_number >= 0),
    competing_event_id   TEXT REFERENCES event_record (event_id) ON DELETE RESTRICT,
    metric_name          TEXT,
    metric_value         REAL,
    categorical_value    TEXT,

    CHECK (ref_start_time IS NULL OR ref_end_time IS NULL OR ref_end_time >= ref_start_time)
) STRICT;

-- -----------------------------------------------------------------------------
-- 11. review_decision  (APPEND-ONLY)
--     FK 17: event_id    -> event_record   (nullable)
--     FK 18: relation_id -> event_relation (nullable)
--
--     Exactly one target. RESTRICT protects the audit trail from cascades.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS review_decision (
    review_id     TEXT NOT NULL PRIMARY KEY,
    event_id      TEXT REFERENCES event_record (event_id) ON DELETE RESTRICT,
    relation_id   TEXT REFERENCES event_relation (relation_id) ON DELETE RESTRICT,
    decision      TEXT NOT NULL
        CHECK (decision IN ('CONFIRMED', 'REJECTED', 'AMENDED')),
    amended_value TEXT,
    reason        TEXT,
    reviewed_at   TEXT NOT NULL
        CHECK (reviewed_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),

    -- Target exclusivity: exactly one of (event_id, relation_id).
    CHECK (
        (event_id IS NOT NULL AND relation_id IS NULL)
        OR (event_id IS NULL AND relation_id IS NOT NULL)
    ),
    -- Amended-value rule.
    CHECK (
        (decision IN ('CONFIRMED', 'REJECTED') AND amended_value IS NULL)
        OR (
            decision = 'AMENDED'
            AND amended_value IS NOT NULL
            AND length(trim(amended_value)) > 0
        )
    )
) STRICT;

-- -----------------------------------------------------------------------------
-- 12. change_record  (APPEND-ONLY)
--     FK 19: event_id    -> event_record    (nullable)
--     FK 20: relation_id -> event_relation  (nullable)
--     FK 21: review_id   -> review_decision (nullable, UNIQUE)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS change_record (
    change_id   TEXT NOT NULL PRIMARY KEY,
    event_id    TEXT REFERENCES event_record (event_id) ON DELETE RESTRICT,
    relation_id TEXT REFERENCES event_relation (relation_id) ON DELETE RESTRICT,
    review_id   TEXT UNIQUE REFERENCES review_decision (review_id) ON DELETE RESTRICT,
    change_type TEXT NOT NULL
        CHECK (change_type IN (
            'EVENT_CREATED',
            'EVENT_UPDATED',
            'RELATION_CREATED',
            'RELATION_STATUS_CHANGED',
            'RELATION_EVIDENCE_UPDATED',
            'RELATION_REASON_UPDATED',
            'REVIEW_RECORDED'
        )),
    source      TEXT NOT NULL
        CHECK (source IN ('AUTOMATED', 'HUMAN_REVIEW')),
    old_value   TEXT,
    new_value   TEXT NOT NULL,
    reason      TEXT,
    created_at  TEXT NOT NULL
        CHECK (created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),

    -- Target exclusivity: exactly one of (event_id, relation_id).
    CHECK (
        (event_id IS NOT NULL AND relation_id IS NULL)
        OR (event_id IS NULL AND relation_id IS NOT NULL)
    ),
    -- Review linkage consistency.
    CHECK (
        (review_id IS NULL AND change_type != 'REVIEW_RECORDED')
        OR (
            review_id IS NOT NULL
            AND change_type = 'REVIEW_RECORDED'
            AND source = 'HUMAN_REVIEW'
        )
    )
) STRICT;

-- =============================================================================
-- TRIGGERS
-- Rules that CHECK constraints cannot express.
-- =============================================================================

-- -----------------------------------------------------------------------------
-- Append-only enforcement: review_decision
-- -----------------------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS trg_review_decision_no_update
BEFORE UPDATE ON review_decision
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'review_decision is append-only: UPDATE is forbidden');
END;

CREATE TRIGGER IF NOT EXISTS trg_review_decision_no_delete
BEFORE DELETE ON review_decision
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'review_decision is append-only: DELETE is forbidden');
END;

-- -----------------------------------------------------------------------------
-- Append-only enforcement: change_record
-- -----------------------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS trg_change_record_no_update
BEFORE UPDATE ON change_record
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'change_record is append-only: UPDATE is forbidden');
END;

CREATE TRIGGER IF NOT EXISTS trg_change_record_no_delete
BEFORE DELETE ON change_record
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'change_record is append-only: DELETE is forbidden');
END;

-- -----------------------------------------------------------------------------
-- Project isolation: video_recording
--   camera_id and sync_group_id must belong to the recording's own project.
-- -----------------------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS trg_video_recording_project_isolation_insert
BEFORE INSERT ON video_recording
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'project isolation: camera belongs to a different project')
    WHERE NEW.camera_id IS NOT NULL
      AND NOT EXISTS (
          SELECT 1 FROM camera
          WHERE camera.camera_id = NEW.camera_id
            AND camera.project_id = NEW.project_id
      );

    SELECT RAISE(ABORT, 'project isolation: synchronization_group belongs to a different project')
    WHERE NEW.sync_group_id IS NOT NULL
      AND NOT EXISTS (
          SELECT 1 FROM synchronization_group
          WHERE synchronization_group.sync_group_id = NEW.sync_group_id
            AND synchronization_group.project_id = NEW.project_id
      );
END;

CREATE TRIGGER IF NOT EXISTS trg_video_recording_project_isolation_update
BEFORE UPDATE ON video_recording
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'project isolation: camera belongs to a different project')
    WHERE NEW.camera_id IS NOT NULL
      AND NOT EXISTS (
          SELECT 1 FROM camera
          WHERE camera.camera_id = NEW.camera_id
            AND camera.project_id = NEW.project_id
      );

    SELECT RAISE(ABORT, 'project isolation: synchronization_group belongs to a different project')
    WHERE NEW.sync_group_id IS NOT NULL
      AND NOT EXISTS (
          SELECT 1 FROM synchronization_group
          WHERE synchronization_group.sync_group_id = NEW.sync_group_id
            AND synchronization_group.project_id = NEW.project_id
      );
END;

-- -----------------------------------------------------------------------------
-- Project isolation: processing_run_recording
--   The parent run and the recording must share one project.
-- -----------------------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS trg_prr_project_isolation_insert
BEFORE INSERT ON processing_run_recording
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'project isolation: processing_run and recording belong to different projects')
    WHERE NOT EXISTS (
        SELECT 1
        FROM processing_run pr
        JOIN video_recording vr ON vr.recording_id = NEW.recording_id
        WHERE pr.processing_run_id = NEW.processing_run_id
          AND pr.project_id = vr.project_id
    );
END;

CREATE TRIGGER IF NOT EXISTS trg_prr_project_isolation_update
BEFORE UPDATE ON processing_run_recording
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'project isolation: processing_run and recording belong to different projects')
    WHERE NOT EXISTS (
        SELECT 1
        FROM processing_run pr
        JOIN video_recording vr ON vr.recording_id = NEW.recording_id
        WHERE pr.processing_run_id = NEW.processing_run_id
          AND pr.project_id = vr.project_id
    );
END;

-- -----------------------------------------------------------------------------
-- Project isolation: event_detection
--   A linked event must live in the same project as the run's recording.
-- -----------------------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS trg_event_detection_project_isolation_insert
BEFORE INSERT ON event_detection
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'project isolation: detection and event belong to different projects')
    WHERE NEW.event_id IS NOT NULL
      AND NOT EXISTS (
          SELECT 1
          FROM processing_run_recording prr
          JOIN processing_run pr        ON pr.processing_run_id = prr.processing_run_id
          JOIN video_recording run_rec  ON run_rec.recording_id = prr.recording_id
          JOIN event_record er          ON er.event_id = NEW.event_id
          JOIN video_recording ev_rec   ON ev_rec.recording_id = er.recording_id
          WHERE prr.processing_run_recording_id = NEW.processing_run_recording_id
            AND run_rec.project_id = ev_rec.project_id
      );
END;

CREATE TRIGGER IF NOT EXISTS trg_event_detection_project_isolation_update
BEFORE UPDATE ON event_detection
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'project isolation: detection and event belong to different projects')
    WHERE NEW.event_id IS NOT NULL
      AND NOT EXISTS (
          SELECT 1
          FROM processing_run_recording prr
          JOIN processing_run pr        ON pr.processing_run_id = prr.processing_run_id
          JOIN video_recording run_rec  ON run_rec.recording_id = prr.recording_id
          JOIN event_record er          ON er.event_id = NEW.event_id
          JOIN video_recording ev_rec   ON ev_rec.recording_id = er.recording_id
          WHERE prr.processing_run_recording_id = NEW.processing_run_recording_id
            AND run_rec.project_id = ev_rec.project_id
      );
END;

-- -----------------------------------------------------------------------------
-- event_relation: project isolation + SAME_INCIDENT cross-recording rule
-- -----------------------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS trg_event_relation_rules_insert
BEFORE INSERT ON event_relation
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'project isolation: related events belong to different projects')
    WHERE NOT EXISTS (
        SELECT 1
        FROM event_record src
        JOIN video_recording src_rec ON src_rec.recording_id = src.recording_id
        JOIN event_record tgt       ON tgt.event_id = NEW.target_event_id
        JOIN video_recording tgt_rec ON tgt_rec.recording_id = tgt.recording_id
        WHERE src.event_id = NEW.source_event_id
          AND src_rec.project_id = tgt_rec.project_id
    );

    SELECT RAISE(ABORT, 'SAME_INCIDENT requires events from different recordings')
    WHERE NEW.relation_type = 'SAME_INCIDENT'
      AND EXISTS (
          SELECT 1
          FROM event_record src
          JOIN event_record tgt
          WHERE src.event_id = NEW.source_event_id
            AND tgt.event_id = NEW.target_event_id
            AND src.recording_id = tgt.recording_id
      );
END;

CREATE TRIGGER IF NOT EXISTS trg_event_relation_rules_update
BEFORE UPDATE ON event_relation
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'project isolation: related events belong to different projects')
    WHERE NOT EXISTS (
        SELECT 1
        FROM event_record src
        JOIN video_recording src_rec ON src_rec.recording_id = src.recording_id
        JOIN event_record tgt       ON tgt.event_id = NEW.target_event_id
        JOIN video_recording tgt_rec ON tgt_rec.recording_id = tgt.recording_id
        WHERE src.event_id = NEW.source_event_id
          AND src_rec.project_id = tgt_rec.project_id
    );

    SELECT RAISE(ABORT, 'SAME_INCIDENT requires events from different recordings')
    WHERE NEW.relation_type = 'SAME_INCIDENT'
      AND EXISTS (
          SELECT 1
          FROM event_record src
          JOIN event_record tgt
          WHERE src.event_id = NEW.source_event_id
            AND tgt.event_id = NEW.target_event_id
            AND src.recording_id = tgt.recording_id
      );
END;

-- -----------------------------------------------------------------------------
-- Project isolation: relation_evidence
--   Source recording and competing event must share the relation's project.
-- -----------------------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS trg_relation_evidence_project_isolation_insert
BEFORE INSERT ON relation_evidence
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'project isolation: evidence source_recording belongs to a different project')
    WHERE NEW.source_recording_id IS NOT NULL
      AND NOT EXISTS (
          SELECT 1
          FROM event_relation rel
          JOIN event_record src           ON src.event_id = rel.source_event_id
          JOIN video_recording src_rec    ON src_rec.recording_id = src.recording_id
          JOIN video_recording evid_rec   ON evid_rec.recording_id = NEW.source_recording_id
          WHERE rel.relation_id = NEW.relation_id
            AND src_rec.project_id = evid_rec.project_id
      );

    SELECT RAISE(ABORT, 'project isolation: evidence competing_event belongs to a different project')
    WHERE NEW.competing_event_id IS NOT NULL
      AND NOT EXISTS (
          SELECT 1
          FROM event_relation rel
          JOIN event_record src         ON src.event_id = rel.source_event_id
          JOIN video_recording src_rec  ON src_rec.recording_id = src.recording_id
          JOIN event_record comp        ON comp.event_id = NEW.competing_event_id
          JOIN video_recording comp_rec ON comp_rec.recording_id = comp.recording_id
          WHERE rel.relation_id = NEW.relation_id
            AND src_rec.project_id = comp_rec.project_id
      );
END;

CREATE TRIGGER IF NOT EXISTS trg_relation_evidence_project_isolation_update
BEFORE UPDATE ON relation_evidence
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'project isolation: evidence source_recording belongs to a different project')
    WHERE NEW.source_recording_id IS NOT NULL
      AND NOT EXISTS (
          SELECT 1
          FROM event_relation rel
          JOIN event_record src           ON src.event_id = rel.source_event_id
          JOIN video_recording src_rec    ON src_rec.recording_id = src.recording_id
          JOIN video_recording evid_rec   ON evid_rec.recording_id = NEW.source_recording_id
          WHERE rel.relation_id = NEW.relation_id
            AND src_rec.project_id = evid_rec.project_id
      );

    SELECT RAISE(ABORT, 'project isolation: evidence competing_event belongs to a different project')
    WHERE NEW.competing_event_id IS NOT NULL
      AND NOT EXISTS (
          SELECT 1
          FROM event_relation rel
          JOIN event_record src         ON src.event_id = rel.source_event_id
          JOIN video_recording src_rec  ON src_rec.recording_id = src.recording_id
          JOIN event_record comp        ON comp.event_id = NEW.competing_event_id
          JOIN video_recording comp_rec ON comp_rec.recording_id = comp.recording_id
          WHERE rel.relation_id = NEW.relation_id
            AND src_rec.project_id = comp_rec.project_id
      );
END;

-- -----------------------------------------------------------------------------
-- change_record: REVIEW_RECORDED must point at the review it audits.
--   The referenced review's target must match this record's target.
-- -----------------------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS trg_change_record_review_link_insert
BEFORE INSERT ON change_record
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'change_record.review_id target does not match change_record target')
    WHERE NEW.review_id IS NOT NULL
      AND NOT EXISTS (
          SELECT 1 FROM review_decision rd
          WHERE rd.review_id = NEW.review_id
            AND rd.event_id IS NEW.event_id
            AND rd.relation_id IS NEW.relation_id
      );
END;

-- =============================================================================
-- INDEXES
-- =============================================================================

-- project-scoped listing and cascade guards
CREATE INDEX IF NOT EXISTS idx_camera_project             ON camera (project_id);
CREATE INDEX IF NOT EXISTS idx_sync_group_project         ON synchronization_group (project_id);
CREATE INDEX IF NOT EXISTS idx_video_recording_project    ON video_recording (project_id);
CREATE INDEX IF NOT EXISTS idx_video_recording_camera     ON video_recording (camera_id);
CREATE INDEX IF NOT EXISTS idx_video_recording_sync_group ON video_recording (sync_group_id);
CREATE INDEX IF NOT EXISTS idx_processing_run_project     ON processing_run (project_id);
CREATE INDEX IF NOT EXISTS idx_processing_run_status      ON processing_run (run_status);

-- run/recording fan-out
CREATE INDEX IF NOT EXISTS idx_prr_run       ON processing_run_recording (processing_run_id);
CREATE INDEX IF NOT EXISTS idx_prr_recording ON processing_run_recording (recording_id);
CREATE INDEX IF NOT EXISTS idx_prr_status    ON processing_run_recording (processing_status);

-- detection -> event aggregation path
CREATE INDEX IF NOT EXISTS idx_event_detection_prr     ON event_detection (processing_run_recording_id);
CREATE INDEX IF NOT EXISTS idx_event_detection_event   ON event_detection (event_id);

-- event lookup by recording and by time window
CREATE INDEX IF NOT EXISTS idx_event_record_recording ON event_record (recording_id);
CREATE INDEX IF NOT EXISTS idx_event_record_type_time ON event_record (event_type, start_time);
CREATE INDEX IF NOT EXISTS idx_event_record_created   ON event_record (created_at);

-- relation traversal (both directions) and evaluation queue
CREATE INDEX IF NOT EXISTS idx_event_relation_source      ON event_relation (source_event_id);
CREATE INDEX IF NOT EXISTS idx_event_relation_target      ON event_relation (target_event_id);
CREATE INDEX IF NOT EXISTS idx_event_relation_status      ON event_relation (relation_status);
CREATE INDEX IF NOT EXISTS idx_event_relation_type_status ON event_relation (relation_type, relation_status);
CREATE INDEX IF NOT EXISTS idx_event_relation_updated     ON event_relation (updated_at);

-- evidence lookup
CREATE INDEX IF NOT EXISTS idx_relation_evidence_relation   ON relation_evidence (relation_id);
CREATE INDEX IF NOT EXISTS idx_relation_evidence_recording  ON relation_evidence (source_recording_id);
CREATE INDEX IF NOT EXISTS idx_relation_evidence_competing  ON relation_evidence (competing_event_id);
CREATE INDEX IF NOT EXISTS idx_relation_evidence_type_role  ON relation_evidence (evidence_type, evidence_role);

-- review / audit history
CREATE INDEX IF NOT EXISTS idx_review_decision_event      ON review_decision (event_id);
CREATE INDEX IF NOT EXISTS idx_review_decision_relation   ON review_decision (relation_id);
CREATE INDEX IF NOT EXISTS idx_review_decision_reviewed   ON review_decision (reviewed_at);
CREATE INDEX IF NOT EXISTS idx_change_record_event        ON change_record (event_id);
CREATE INDEX IF NOT EXISTS idx_change_record_relation     ON change_record (relation_id);
-- change_record(review_id) is already indexed by its UNIQUE constraint.
CREATE INDEX IF NOT EXISTS idx_change_record_created      ON change_record (created_at);
CREATE INDEX IF NOT EXISTS idx_change_record_type_created ON change_record (change_type, created_at);
