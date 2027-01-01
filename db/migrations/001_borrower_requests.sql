CREATE SCHEMA IF NOT EXISTS cases;
REVOKE ALL ON SCHEMA cases FROM PUBLIC;

CREATE TABLE cases.requests (
    request_id       INTEGER PRIMARY KEY,
    loan_id          INTEGER NOT NULL,
    received_on      DATE NOT NULL,
    sender           TEXT NOT NULL,
    sender_verified  BOOLEAN NOT NULL,
    message          TEXT NOT NULL,
    attachments      TEXT[] NOT NULL DEFAULT '{}'
);
COMMENT ON COLUMN cases.requests.sender_verified IS 'True if the message came from the contact registered for the borrower';

-- Each visitor of the demo works on a private copy of the decisions.
CREATE TABLE cases.sessions (
    session_id  UUID PRIMARY KEY,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE cases.events (
    event_id     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    loan_id      INTEGER NOT NULL,
    session_id   UUID REFERENCES cases.sessions ON DELETE CASCADE,
    kind         TEXT NOT NULL CHECK (kind IN ('late_fee_waived', 'hardship_started', 'refinanced', 'person_authorized')),
    happened_on  DATE NOT NULL,
    detail       TEXT NOT NULL DEFAULT ''
);
COMMENT ON COLUMN cases.events.session_id IS 'Null for the history that every visitor shares';
CREATE INDEX ON cases.events (loan_id);

CREATE TABLE cases.proposals (
    proposal_id  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id   UUID NOT NULL REFERENCES cases.sessions ON DELETE CASCADE,
    request_id   INTEGER NOT NULL,
    source       TEXT NOT NULL CHECK (source IN ('assistant', 'mcp')),
    content      JSONB NOT NULL,
    approver     TEXT NOT NULL CHECK (approver IN ('agent', 'supervisor')),
    fingerprint  TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected', 'expired')),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX one_open_proposal ON cases.proposals (session_id, request_id) WHERE status IN ('pending', 'approved');

CREATE TABLE cases.plans (
    proposal_id  UUID PRIMARY KEY REFERENCES cases.proposals ON DELETE CASCADE,
    loan_id      INTEGER NOT NULL,
    action       TEXT NOT NULL,
    terms        JSONB NOT NULL,
    schedule     JSONB NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE cases.audit (
    audit_id     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    session_id   UUID NOT NULL REFERENCES cases.sessions ON DELETE CASCADE,
    request_id   INTEGER NOT NULL,
    proposal_id  UUID,
    actor        TEXT NOT NULL,
    event        TEXT NOT NULL,
    detail       TEXT NOT NULL DEFAULT '',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ON cases.audit (session_id, request_id);

CREATE FUNCTION cases.protect_proposal() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status <> 'pending' THEN
        RAISE EXCEPTION 'Proposal % is already %', OLD.proposal_id, OLD.status;
    END IF;
    IF to_jsonb(NEW) - 'status' <> to_jsonb(OLD) - 'status' THEN
        RAISE EXCEPTION 'The content of a proposal cannot change';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER protect_proposal BEFORE UPDATE ON cases.proposals
    FOR EACH ROW EXECUTE FUNCTION cases.protect_proposal();

CREATE FUNCTION cases.require_approval() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM cases.proposals WHERE proposal_id = NEW.proposal_id AND status = 'approved') THEN
        RAISE EXCEPTION 'A plan needs an approved proposal';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER require_approval BEFORE INSERT ON cases.plans
    FOR EACH ROW EXECUTE FUNCTION cases.require_approval();

-- Rows can only disappear with their whole session, through the foreign key.
CREATE FUNCTION cases.keep_history() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' AND pg_trigger_depth() > 1 THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'The % table keeps its history', TG_TABLE_NAME;
END $$;
CREATE TRIGGER keep_history BEFORE UPDATE OR DELETE ON cases.audit
    FOR EACH ROW EXECUTE FUNCTION cases.keep_history();
CREATE TRIGGER keep_history BEFORE UPDATE OR DELETE ON cases.plans
    FOR EACH ROW EXECUTE FUNCTION cases.keep_history();
