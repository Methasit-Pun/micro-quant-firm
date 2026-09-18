-- 002_validation_registry: operational tables for the G2 trial counter and
-- the G4 strategy registry. meta_* tables are operational, not point-in-time
-- facts (see snapshot.py) -- they record what the operator has done, not
-- what the market did, so they carry no knowledge_date/ingested_at columns.

-- Append-only trial log (G2 requirement 2): one row per gauntlet run.
-- Counting is `count(*) WHERE theme = ?`, never an update-in-place, so a
-- theme's trial count cannot be quietly reset by mutating a row.
CREATE TABLE meta_trial_counter (
    theme          VARCHAR   NOT NULL,
    spec_hash      VARCHAR   NOT NULL,
    note           VARCHAR   NOT NULL,
    oos_sharpe     DOUBLE,             -- feeds G2's variance_of_trial_sharpes as history accrues
    recorded_at    TIMESTAMP NOT NULL
);

-- One row per (strategy_id, strategy_version); updated in place as new
-- verdicts arrive (unlike the trial log, current status is exactly what
-- `mqf strategy list`/`promote` need, not a history -- the history lives in
-- runs/journal.md and runs/gauntlet/*).
--
-- 001_initial shipped an earlier, never-used single-column-PK stub of this
-- table (strategy_id only, no version). Nothing reads or writes that shape
-- (mqf.validation.registry.StrategyRegistry is the only caller and always
-- used this richer one) -- migrations are forward-only, so replace it here
-- rather than editing the already-applied 001.
DROP TABLE IF EXISTS meta_strategy_registry;

CREATE TABLE meta_strategy_registry (
    strategy_id       VARCHAR   NOT NULL,
    strategy_version  INTEGER   NOT NULL,
    status            VARCHAR   NOT NULL,  -- CANDIDATE | PASSED | PROMOTED | RETIRED | REJECTED
    spec_hash         VARCHAR,
    theme             VARCHAR,
    trials_used       INTEGER   NOT NULL DEFAULT 0,
    last_verdict      VARCHAR,             -- PASS | FAIL
    last_verdict_json VARCHAR,
    verdict_at        TIMESTAMP,
    promoted_at       TIMESTAMP,
    updated_at        TIMESTAMP NOT NULL,
    PRIMARY KEY (strategy_id, strategy_version)
);
