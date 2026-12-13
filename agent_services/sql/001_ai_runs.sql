-- Apply once as the AI schema owner, not the runtime role or Backend.
CREATE TABLE public.ai_runs (
    run_id text COLLATE "C" PRIMARY KEY,
    client_id text COLLATE "C" NOT NULL,
    profile_id text COLLATE "C" NOT NULL,
    dialog_id text COLLATE "C" NOT NULL,
    message_id text COLLATE "C" NOT NULL,
    agent_id text COLLATE "C" NOT NULL,
    status text NOT NULL DEFAULT 'queued',
    result_text text,
    error_code text,
    UNIQUE (profile_id, dialog_id, message_id),
    CHECK (
        (status IN ('queued', 'running') AND result_text IS NULL AND error_code IS NULL)
        OR (status = 'succeeded' AND result_text IS NOT NULL AND result_text ~ '[^[:space:]]'
            AND error_code IS NULL)
        OR (status = 'failed' AND result_text IS NULL AND error_code IS NOT NULL
            AND error_code IN ('STATE_MIGRATION_FAILED', 'PROVIDER_UNAVAILABLE',
                               'INVALID_AGENT_RESULT', 'EXECUTION_FAILED'))
    )
);

-- A queued row is the pending job. The HTTP role cannot publish a result.
GRANT SELECT, INSERT (run_id, client_id, profile_id, dialog_id, message_id, agent_id)
    ON public.ai_runs TO ai;
