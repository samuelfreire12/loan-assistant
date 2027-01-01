CREATE TABLE app.spans (
    trace_id    TEXT NOT NULL,
    span_id     TEXT NOT NULL,
    parent_id   TEXT,
    name        TEXT NOT NULL,
    started_at  TIMESTAMPTZ NOT NULL,
    ms          DOUBLE PRECISION NOT NULL,
    error       TEXT,
    attributes  JSONB NOT NULL,
    PRIMARY KEY (trace_id, span_id)
);
CREATE INDEX ON app.spans (started_at);

CREATE TABLE app.spending (
    month  DATE PRIMARY KEY,
    cost   NUMERIC(12, 6) NOT NULL
);
