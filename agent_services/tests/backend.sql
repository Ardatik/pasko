-- Test-only Backend objects in a disposable cluster, owned by backend.
CREATE DOMAIN message_key AS text COLLATE "C"
    CHECK (VALUE ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$');

CREATE TABLE dialogs (
    profile_id message_key,
    dialog_id message_key,
    ai_allowed boolean NOT NULL DEFAULT true,
    PRIMARY KEY (profile_id, dialog_id)
);

CREATE TABLE messages (
    profile_id message_key,
    dialog_id message_key,
    message_id message_key,
    position bigint NOT NULL CHECK (position > 0),
    role text NOT NULL CHECK (role IN ('user', 'assistant')),
    content text NOT NULL CHECK (content <> ''),
    agent_id text COLLATE "C" CHECK (agent_id ~ '^[a-z][a-z0-9_]{0,63}$'),
    run_id message_key,
    -- Only a user row can be the target of a run; an answer references that same scope.
    input_run message_key GENERATED ALWAYS AS
        (CASE WHEN role = 'user' THEN run_id END) STORED UNIQUE,
    hidden boolean NOT NULL DEFAULT false,
    deleted boolean NOT NULL DEFAULT false,
    ai_allowed boolean NOT NULL DEFAULT true,
    PRIMARY KEY (profile_id, dialog_id, message_id),
    UNIQUE (profile_id, dialog_id, position),
    FOREIGN KEY (profile_id, dialog_id) REFERENCES dialogs,
    UNIQUE (profile_id, dialog_id, agent_id, input_run),
    FOREIGN KEY (profile_id, dialog_id, agent_id, run_id)
        REFERENCES messages (profile_id, dialog_id, agent_id, input_run),
    CHECK (run_id IS NULL OR agent_id IS NOT NULL)
);

CREATE UNIQUE INDEX one_visible_reply ON messages (run_id)
    WHERE role = 'assistant' AND ai_allowed AND NOT hidden AND NOT deleted;

-- Changes in visibility are allowed; edits must be new messages.
CREATE FUNCTION immutable_message() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'immutable message' USING ERRCODE = 'check_violation';
END;
$$;
CREATE TRIGGER immutable_message BEFORE UPDATE OF
    profile_id, dialog_id, message_id, position, role, content, agent_id, run_id
    ON messages FOR EACH ROW EXECUTE FUNCTION immutable_message();

CREATE VIEW v_ai_messages_v1 WITH (security_barrier = true) AS
    SELECT m.profile_id, m.dialog_id, m.message_id, m.position,
           m.role, m.content, m.agent_id, m.run_id
      FROM messages m JOIN dialogs d USING (profile_id, dialog_id)
     WHERE d.ai_allowed AND m.ai_allowed AND NOT m.hidden AND NOT m.deleted;

GRANT SELECT ON v_ai_messages_v1 TO ai, ai_worker;
