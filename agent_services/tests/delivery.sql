-- Test Backend only. The existing immutable message holds all five command fields.
-- messages.input_run is unique for user messages, and the existing composite FK
-- binds each assistant message to the user of the same run, agent and dialog.
ALTER TABLE messages ADD COLUMN written_by name NOT NULL DEFAULT current_user;
CREATE UNIQUE INDEX one_reply_per_run ON messages(run_id) WHERE role='assistant';

CREATE TABLE deliveries (
    run_id message_key PRIMARY KEY REFERENCES messages(input_run),
    phase text NOT NULL DEFAULT 'send' CHECK (phase IN (
        'send','unknown','poll','delivered','failed','blocked','conflict','rejected'
    )),
    next_at timestamptz,
    revision bigint NOT NULL DEFAULT 0,
    replayed boolean NOT NULL DEFAULT false,
    failures integer NOT NULL DEFAULT 0,
    diagnostic text
);
