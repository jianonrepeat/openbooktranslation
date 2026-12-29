-- E07 Verifying review corrections: whether an LLM verification agreed each correction held up.
-- One current verification per block, while its translation is unchanged (text_hash guards it,
-- like a finding dismissal). A manual edit, a retranslation or another review revision deletes
-- it (_text_changed also removes verifications).

CREATE TABLE IF NOT EXISTS verifications (
    block_id     TEXT PRIMARY KEY REFERENCES blocks (id),
    verdict      TEXT NOT NULL CHECK (verdict IN ('ok', 'flagged')),
    text_hash    TEXT NOT NULL,                 -- SHA-256 (hex) of the translation verified
    reason       TEXT NOT NULL DEFAULT '',      -- trimmed to 500 chars
    dismissed_at TEXT,                          -- NULL while not dismissed ("marked as fine")
    engine       TEXT,
    model        TEXT,
    created_at   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_verifications_verdict ON verifications (verdict);
