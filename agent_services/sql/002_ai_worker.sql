-- Apply after 001, in one transaction as the AI owner. No Backend DDL.
ALTER TABLE public.ai_runs
    ADD COLUMN attempt bigint NOT NULL DEFAULT 0 CHECK (attempt >= 0),
    ADD COLUMN lease_key uuid,
    ADD COLUMN lease_until timestamptz,
    ADD COLUMN queued_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    ADD COLUMN provider_calls integer NOT NULL DEFAULT 0 CHECK (provider_calls >= 0),
    ADD COLUMN checkpoint_text text,
    ADD COLUMN state_version integer CHECK (state_version > 0),
    ADD COLUMN context_ids text[],
    ADD CHECK ((lease_key IS NULL) = (lease_until IS NULL)),
    ADD CHECK ((status = 'running' AND attempt > 0) = (lease_key IS NOT NULL)),
    ADD CHECK (checkpoint_text IS NULL OR (
        status = 'running' AND state_version IS NOT NULL AND context_ids IS NOT NULL
        AND cardinality(context_ids) > 0 AND checkpoint_text ~ '[^[:space:]]'
    ));

CREATE INDEX ai_ready ON public.ai_runs (coalesce(lease_until, queued_at), run_id)
    WHERE status IN ('queued', 'running');

-- Do not expose a live lease or uncommitted-to-the-client output to HTTP.
REVOKE SELECT ON public.ai_runs FROM ai;
GRANT SELECT (run_id, client_id, profile_id, dialog_id, message_id, agent_id,
              status, result_text, error_code, context_ids) ON public.ai_runs TO ai;

CREATE FUNCTION public.ai_claim(seconds integer)
RETURNS TABLE (run_id text, profile_id text, dialog_id text, message_id text, agent_id text,
               attempt bigint, lease_key uuid, checkpoint_text text, state_version integer,
               context_ids text[])
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    WITH candidate AS (
        SELECT r.run_id FROM public.ai_runs r
        WHERE r.client_id = 'backend' AND r.status IN ('queued', 'running')
          AND (r.lease_until IS NULL OR r.lease_until <= statement_timestamp())
          AND seconds BETWEEN 1 AND 86400
        ORDER BY coalesce(r.lease_until, r.queued_at), r.run_id
        LIMIT 1 FOR UPDATE SKIP LOCKED
    )
    UPDATE public.ai_runs r SET status = 'running', attempt = r.attempt + 1,
        lease_key = gen_random_uuid(), lease_until = clock_timestamp() + make_interval(secs => seconds)
    FROM candidate c WHERE r.run_id = c.run_id
    RETURNING r.run_id, r.profile_id, r.dialog_id, r.message_id, r.agent_id,
              r.attempt, r.lease_key, r.checkpoint_text, r.state_version, r.context_ids
$$;
REVOKE ALL ON FUNCTION public.ai_claim(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.ai_claim(integer) TO ai_worker;


-- Check wall time AFTER obtaining the lock: even an unchanged row can have expired
-- while waiting. The lock lasts only until this short write transaction ends.
CREATE FUNCTION public.ai_lock(id text, ticket uuid) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    deadline timestamptz;
BEGIN
    SELECT lease_until INTO STRICT deadline FROM public.ai_runs
        WHERE run_id = id AND status = 'running' AND lease_key = ticket FOR UPDATE;
    IF deadline <= clock_timestamp() THEN
        RAISE no_data_found;
    END IF;
END;
$$;
REVOKE ALL ON FUNCTION public.ai_lock(text, uuid) FROM PUBLIC;

-- Charge the dispatch before the call. A crash cannot reset the retry budget.
CREATE FUNCTION public.ai_reserve(id text, ticket uuid, budget integer, seconds integer)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    PERFORM public.ai_lock(id, ticket);
    UPDATE public.ai_runs SET provider_calls = provider_calls + 1,
        lease_until = clock_timestamp() + make_interval(secs => seconds)
    WHERE run_id = id AND checkpoint_text IS NULL AND provider_calls < budget
        AND seconds BETWEEN 1 AND 86400;
    RETURN FOUND;
END;
$$;

CREATE FUNCTION public.ai_save(id text, ticket uuid, answer text, version integer, inputs text[])
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    PERFORM public.ai_lock(id, ticket);
    UPDATE public.ai_runs SET checkpoint_text = answer, state_version = version, context_ids = inputs
        WHERE run_id = id AND checkpoint_text IS NULL AND answer IS NOT NULL
          AND provider_calls > 0 AND inputs[cardinality(inputs)] = message_id;
    IF NOT FOUND THEN
        RAISE check_violation;
    END IF;
END;
$$;

-- Success can only promote an existing checkpoint, never caller-supplied result text.
CREATE FUNCTION public.ai_finish(id text, ticket uuid, failure text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    PERFORM public.ai_lock(id, ticket);
    UPDATE public.ai_runs SET
        status = CASE WHEN failure IS NULL THEN 'succeeded' ELSE 'failed' END,
        result_text = CASE WHEN failure IS NULL THEN checkpoint_text END,
        error_code = failure,
        context_ids = CASE WHEN failure IS NULL THEN context_ids END,
        checkpoint_text = NULL, lease_key = NULL, lease_until = NULL
    WHERE run_id = id;
END;
$$;

REVOKE ALL ON FUNCTION public.ai_reserve(text, uuid, integer, integer),
    public.ai_save(text, uuid, text, integer, text[]), public.ai_finish(text, uuid, text)
    FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.ai_reserve(text, uuid, integer, integer),
    public.ai_save(text, uuid, text, integer, text[]), public.ai_finish(text, uuid, text)
    TO ai_worker;
