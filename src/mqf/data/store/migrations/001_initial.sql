-- 001_initial: bitemporal PIT schema. See docs/DATA-MODEL.md.
-- Forward-only: there are no down-migrations. The store is rebuildable from
-- the Parquet lake, so the recovery path is rebuild, not rollback.

-- ============================================================================
-- Dimensions
-- ============================================================================

CREATE TABLE dim_security (
    symbol             VARCHAR NOT NULL,
    name_th            VARCHAR,
    name_en            VARCHAR,
    board              VARCHAR NOT NULL,
    sector             VARCHAR,
    industry           VARCHAR,
    listing_date       DATE,
    delisting_date     DATE,
    delisting_reason   VARCHAR,
    par_value          DECIMAL(18,4),
    isin               VARCHAR,
    source             VARCHAR NOT NULL,
    knowledge_date     DATE NOT NULL,
    ingested_at        TIMESTAMP NOT NULL,
    PRIMARY KEY (symbol, knowledge_date)
);

-- derived=TRUE marks rows inferred from price data presence rather than from the
-- official SET holiday schedule (B5 requirement 3).
CREATE TABLE dim_trading_calendar (
    calendar_date  DATE    NOT NULL PRIMARY KEY,
    is_trading_day BOOLEAN NOT NULL,
    session        VARCHAR NOT NULL,
    holiday_name   VARCHAR,
    derived        BOOLEAN NOT NULL DEFAULT FALSE
);

-- ============================================================================
-- Facts — every one carries knowledge_date and ingested_at (C1 requirement 2)
-- ============================================================================

CREATE TABLE fact_price_eod (
    symbol             VARCHAR NOT NULL,
    trade_date         DATE NOT NULL,
    open               DECIMAL(18,4),
    high               DECIMAL(18,4),
    low                DECIMAL(18,4),
    close              DECIMAL(18,4),
    prev_close         DECIMAL(18,4),
    volume             BIGINT,
    value_thb          DECIMAL(20,2),
    trades             INTEGER,
    is_halted          BOOLEAN NOT NULL DEFAULT false,
    ceiling            DECIMAL(18,4),
    floor              DECIMAL(18,4),
    source             VARCHAR NOT NULL,
    knowledge_date     DATE NOT NULL,
    ingested_at        TIMESTAMP NOT NULL,
    PRIMARY KEY (symbol, trade_date, source)
);

-- announce_date nullable: when unavailable, knowledge_date = ex_date and
-- knowledge_date_estimated = TRUE (B3 requirement 3).
CREATE TABLE fact_corporate_action (
    symbol                   VARCHAR   NOT NULL,
    action_type              VARCHAR   NOT NULL,
    announce_date            DATE,
    ex_date                  DATE      NOT NULL,
    record_date              DATE,
    pay_date                 DATE,
    value                    DECIMAL(18,6),
    ratio_from               DECIMAL(18,6),
    ratio_to                 DECIMAL(18,6),
    currency                 VARCHAR   NOT NULL DEFAULT 'THB',
    knowledge_date_estimated BOOLEAN   NOT NULL DEFAULT FALSE,
    source                   VARCHAR   NOT NULL,
    knowledge_date           DATE      NOT NULL,
    ingested_at              TIMESTAMP NOT NULL,
    PRIMARY KEY (symbol, action_type, ex_date)
);

-- source_label preserves the original investor-type label from the source so
-- a source-side rename is detectable (B4 requirement 2).
CREATE TABLE fact_investor_flow (
    trade_date     DATE         NOT NULL,
    investor_type  VARCHAR      NOT NULL,
    buy_value_thb  DECIMAL(20,2) NOT NULL,
    sell_value_thb DECIMAL(20,2) NOT NULL,
    net_value_thb  DECIMAL(20,2) NOT NULL,
    market         VARCHAR      NOT NULL,
    source_label   VARCHAR,
    knowledge_date DATE         NOT NULL,
    ingested_at    TIMESTAMP    NOT NULL,
    PRIMARY KEY (trade_date, investor_type, market)
);

CREATE TABLE fact_fundamental (
    symbol                     VARCHAR NOT NULL,
    period_end                 DATE NOT NULL,
    period_type                VARCHAR NOT NULL,
    metric                     VARCHAR NOT NULL,
    value                      DECIMAL(24,4),
    unit                       VARCHAR,
    restatement_seq            SMALLINT NOT NULL DEFAULT 0,
    knowledge_date             DATE NOT NULL,
    knowledge_date_estimated   BOOLEAN NOT NULL DEFAULT false,
    source                     VARCHAR,
    ingested_at                TIMESTAMP NOT NULL,
    PRIMARY KEY (symbol, period_end, period_type, metric, restatement_seq)
);

CREATE TABLE fact_announcement (
    announcement_id    VARCHAR NOT NULL PRIMARY KEY,
    symbol             VARCHAR,
    published_at       TIMESTAMP NOT NULL,
    category           VARCHAR,
    title_th           VARCHAR,
    title_en           VARCHAR,
    url                VARCHAR,
    raw_text_path      VARCHAR,
    knowledge_date     DATE NOT NULL,
    ingested_at        TIMESTAMP NOT NULL
);

CREATE TABLE fact_index_membership (
    index_name         VARCHAR NOT NULL,
    symbol             VARCHAR NOT NULL,
    effective_from     DATE NOT NULL,
    effective_to       DATE,
    knowledge_date     DATE NOT NULL,
    ingested_at        TIMESTAMP NOT NULL,
    PRIMARY KEY (index_name, symbol, effective_from)
);

-- ============================================================================
-- Operational / meta tables (docs/DATA-MODEL.md §2.10)
-- ============================================================================

-- dataset identifies which logical table is being loaded; params is a JSON blob.
CREATE TABLE meta_ingest_run (
    run_id       VARCHAR   NOT NULL PRIMARY KEY,
    source       VARCHAR   NOT NULL,
    dataset      VARCHAR   NOT NULL,
    started_at   TIMESTAMP NOT NULL,
    finished_at  TIMESTAMP,
    rows_written BIGINT,
    status       VARCHAR   NOT NULL,
    error        VARCHAR,
    params       VARCHAR
);

CREATE TABLE meta_snapshot (
    snapshot_hash      VARCHAR NOT NULL,
    computed_at        TIMESTAMP NOT NULL,
    per_table_json     VARCHAR NOT NULL,
    PRIMARY KEY (snapshot_hash, computed_at)
);

CREATE TABLE meta_quality_issue (
    issue_id           VARCHAR NOT NULL PRIMARY KEY,
    check_id           VARCHAR NOT NULL,
    severity           VARCHAR NOT NULL,
    table_name         VARCHAR,
    symbol             VARCHAR,
    trade_date         DATE,
    detail             VARCHAR,
    detected_at        TIMESTAMP NOT NULL
);

CREATE TABLE meta_strategy_registry (
    strategy_id        VARCHAR NOT NULL PRIMARY KEY,
    status             VARCHAR NOT NULL,
    trials_used        INTEGER NOT NULL DEFAULT 0,
    last_verdict       VARCHAR,
    promoted_at        TIMESTAMP
);

-- ============================================================================
-- Indexes on the hot read paths (C1 requirement 8)
-- ============================================================================

CREATE INDEX idx_price_eod_symbol_date ON fact_price_eod (symbol, trade_date);
CREATE INDEX idx_price_eod_knowledge ON fact_price_eod (knowledge_date);

CREATE INDEX idx_corp_action_symbol_ex ON fact_corporate_action (symbol, ex_date);
CREATE INDEX idx_corp_action_knowledge ON fact_corporate_action (knowledge_date);

CREATE INDEX idx_fundamental_symbol_period ON fact_fundamental (symbol, period_end);
CREATE INDEX idx_fundamental_knowledge ON fact_fundamental (knowledge_date);

CREATE INDEX idx_flow_date ON fact_investor_flow (trade_date);
CREATE INDEX idx_flow_knowledge ON fact_investor_flow (knowledge_date);

CREATE INDEX idx_announcement_symbol ON fact_announcement (symbol, published_at);
CREATE INDEX idx_announcement_knowledge ON fact_announcement (knowledge_date);

CREATE INDEX idx_index_membership_symbol ON fact_index_membership (symbol, effective_from);
