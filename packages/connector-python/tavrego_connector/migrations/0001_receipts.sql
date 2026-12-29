CREATE TABLE tavrego_connector_receipts (
    operation_id uuid PRIMARY KEY,
    binding varchar(64) NOT NULL,
    result text,
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);
