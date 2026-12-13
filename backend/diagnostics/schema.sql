-- Run as backend. One process row is the transaction boundary for the local cabinet.
CREATE TABLE diagnostic_processes (
    process_id text COLLATE "C" PRIMARY KEY, profile_id text COLLATE "C" NOT NULL,
    dialog_id text COLLATE "C" NOT NULL, owner_id text NOT NULL, active boolean NOT NULL DEFAULT true,
    version_id text NOT NULL, input_revision bigint NOT NULL CHECK(input_revision>0),
    revision bigint NOT NULL DEFAULT 1, diagnosis_id text UNIQUE,
    snapshot jsonb NOT NULL, state jsonb NOT NULL DEFAULT '{}',
    UNIQUE(process_id,profile_id,dialog_id)
);
CREATE TABLE diagnostic_inputs (
    run_id text COLLATE "C" PRIMARY KEY, input_id text COLLATE "C" UNIQUE NOT NULL,
    profile_id text NOT NULL, dialog_id text NOT NULL, process_id text NOT NULL,
    diagnosis_id text NOT NULL, version_id text NOT NULL, input_revision bigint NOT NULL,
    agent_id text NOT NULL, task text NOT NULL, payload jsonb NOT NULL,
    delivery text NOT NULL DEFAULT 'pending', receipt jsonb, next_poll timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY(process_id,profile_id,dialog_id) REFERENCES diagnostic_processes(process_id,profile_id,dialog_id)
);
CREATE FUNCTION freeze_input() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF (to_jsonb(OLD) - ARRAY['delivery','receipt','next_poll']) <>
    (to_jsonb(NEW) - ARRAY['delivery','receipt','next_poll']) OR OLD.receipt IS NOT NULL THEN
   RAISE EXCEPTION 'Immutable assignment';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER frozen BEFORE UPDATE ON diagnostic_inputs FOR EACH ROW EXECUTE FUNCTION freeze_input();
CREATE VIEW v_ai_inputs_v2 WITH (security_barrier=true) AS
 SELECT i.run_id,i.profile_id,i.dialog_id,i.input_id,i.agent_id,i.task,
        i.process_id,i.diagnosis_id,i.version_id,i.input_revision,i.payload
 FROM diagnostic_inputs i JOIN diagnostic_processes p
 USING (process_id,profile_id,dialog_id,version_id,input_revision,diagnosis_id)
 WHERE p.active;
GRANT SELECT(run_id,profile_id,dialog_id,input_id,agent_id,task,process_id,diagnosis_id,version_id,input_revision)
 ON v_ai_inputs_v2 TO ai;
GRANT SELECT ON v_ai_inputs_v2 TO ai_worker;
CREATE TABLE diagnostic_commands (
 owner_id text,profile_id text, key text, process_id text REFERENCES diagnostic_processes(process_id),
 request jsonb NOT NULL, response jsonb NOT NULL, PRIMARY KEY(owner_id,profile_id,key)
);
