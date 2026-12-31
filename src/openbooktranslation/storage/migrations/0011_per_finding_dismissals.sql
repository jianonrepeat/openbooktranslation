-- E12 follow-up: dismissals are per finding, not per (block, check).
-- Previously qa_dismissals was keyed by (block_id, "check"), so marking one finding as fine
-- also dismissed every other finding of the same check in the same block. Now each dismissal
-- targets a specific finding (by id), so two glossary findings in one block can be dismissed
-- independently.

ALTER TABLE qa_dismissals RENAME TO qa_dismissals_old;

CREATE TABLE qa_dismissals (
    block_id   TEXT NOT NULL REFERENCES blocks (id),
    "check"    TEXT NOT NULL,                            -- placeholders | length_ratio | ...
    finding_id INTEGER REFERENCES qa_findings (id) ON DELETE SET NULL,
    text_hash  TEXT NOT NULL,                            -- SHA-256 (hex) of the translation
    created_at TEXT NOT NULL,
    dismissed_by TEXT NOT NULL DEFAULT 'user'
    CHECK (dismissed_by IN ('user', 'review')),         -- 'user' or 'review'
    reason     TEXT,                                     -- the reviewer's explanation
    engine     TEXT,                                     -- engine that reviewed it
    model      TEXT,                                     -- model that reviewed it
    job_id     INTEGER REFERENCES jobs (id),             -- review job
    PRIMARY KEY (block_id, "check", finding_id)
);

-- Migrate existing rows: each (block_id, check) dismissal maps to the first matching finding.
-- Who dismissed it (user or review) and why, and which engine and model judged it, are kept.
INSERT INTO qa_dismissals (block_id, "check", finding_id, text_hash, created_at,
    dismissed_by, reason, engine, model, job_id)
SELECT o.block_id, o."check",
       (SELECT f.id FROM qa_findings f
        WHERE f.block_id = o.block_id AND f."check" = o."check"
        LIMIT 1),
       o.text_hash, o.created_at, o.dismissed_by, o.reason, o.engine, o.model, o.job_id
FROM qa_dismissals_old o;

DROP TABLE qa_dismissals_old;

CREATE INDEX idx_qa_dismissals_block ON qa_dismissals (block_id);
CREATE INDEX idx_qa_dismissals_check ON qa_dismissals ("check");
