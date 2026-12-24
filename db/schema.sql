-- Two schemas with different owners of trust:
--   lending  the data the assistant may read, through a read-only user
--   app      what the application needs, which the assistant can never see
CREATE EXTENSION IF NOT EXISTS vector;

DROP SCHEMA IF EXISTS lending CASCADE;
CREATE SCHEMA lending;

CREATE TABLE lending.loans (
    loan_id              INTEGER PRIMARY KEY,
    state                CHAR(2) NOT NULL,
    amount               NUMERIC(10, 2) NOT NULL,
    annual_rate          NUMERIC(5, 2) NOT NULL,
    term_months          INTEGER NOT NULL,
    disbursed_on         DATE NOT NULL,
    installments_paid    INTEGER NOT NULL,
    installments_overdue INTEGER NOT NULL,
    total_paid           NUMERIC(10, 2) NOT NULL,
    days_past_due        INTEGER NOT NULL,
    status               TEXT NOT NULL
);

CREATE TABLE lending.installments (
    loan_id  INTEGER NOT NULL REFERENCES lending.loans,
    number   INTEGER NOT NULL,
    due_on   DATE NOT NULL,
    amount   NUMERIC(10, 2) NOT NULL,
    paid_on  DATE,
    PRIMARY KEY (loan_id, number)
);

-- The assistant reads these comments to learn what each column means.
COMMENT ON TABLE lending.loans IS 'One row per loan';
COMMENT ON COLUMN lending.loans.state IS 'State of the borrower: CA, TX, FL, NY or IL';
COMMENT ON COLUMN lending.loans.amount IS 'Amount lent, in US dollars';
COMMENT ON COLUMN lending.loans.annual_rate IS 'Annual interest rate as a percentage: 24.50 means 24.5%';
COMMENT ON COLUMN lending.loans.term_months IS 'Number of monthly installments: 6, 12, 18 or 24';
COMMENT ON COLUMN lending.loans.installments_overdue IS 'Installments past their due date and not paid';
COMMENT ON COLUMN lending.loans.total_paid IS 'Sum of the installments already paid, in US dollars, interest included';
COMMENT ON COLUMN lending.loans.days_past_due IS 'Days since the oldest unpaid installment was due, or 0';
COMMENT ON COLUMN lending.loans.status IS 'paid_off, current, late (1 to 30 days past due) or delinquent (more than 30)';
COMMENT ON TABLE lending.installments IS 'One row per scheduled installment';
COMMENT ON COLUMN lending.installments.number IS 'Position of the installment in its loan, starting at 1';
COMMENT ON COLUMN lending.installments.amount IS 'Amount due, in US dollars';
COMMENT ON COLUMN lending.installments.paid_on IS 'Payment date, or null if it is not paid';

CREATE SCHEMA IF NOT EXISTS app;

DROP TABLE IF EXISTS app.policy_sections;
CREATE TABLE app.policy_sections (
    id         TEXT PRIMARY KEY,          -- for example late-fees#grace-period
    title      TEXT NOT NULL,
    content    TEXT NOT NULL,
    embedding  VECTOR(1536),              -- null while no AI key is configured
    words      TSVECTOR GENERATED ALWAYS AS (to_tsvector('english', title || ' ' || content)) STORED
);

CREATE TABLE IF NOT EXISTS app.usage (
    day     DATE NOT NULL,
    client  TEXT NOT NULL,                -- 'all', or a daily hash that does not reveal the address
    asked   INTEGER NOT NULL,
    PRIMARY KEY (day, client)
);

CREATE TABLE IF NOT EXISTS app.answers (
    key         TEXT PRIMARY KEY,         -- hash of the question and the assistant version
    question    TEXT NOT NULL,
    answer      JSONB NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
