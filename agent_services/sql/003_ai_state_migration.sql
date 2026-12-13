-- Apply after 002 as ai_owner, in one transaction with the workers stopped.
-- An existing 002 answer stays readable and untouched until its owner resumes it.
ALTER TABLE public.ai_runs
    ADD COLUMN next_step text COLLATE "C",
    ADD COLUMN original_checkpoint jsonb;

-- PostgreSQL cannot extend RETURNS TABLE with CREATE OR REPLACE. Return the active
-- cursor atomically with the lease, never the owner's copy of the old checkpoint.
DROP FUNCTION public.ai_claim(integer);
CREATE FUNCTION public.ai_claim(seconds integer)
RETURNS TABLE (run_id text, profile_id text, dialog_id text, message_id text, agent_id text,
               attempt bigint, lease_key uuid, checkpoint_text text, state_version integer,
               context_ids text[], next_step text)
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
              r.attempt, r.lease_key, r.checkpoint_text, r.state_version, r.context_ids, r.next_step
$$;
REVOKE ALL ON FUNCTION public.ai_claim(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.ai_claim(integer) TO ai_worker;

CREATE FUNCTION public.ai_snapshot(r public.ai_runs) RETURNS jsonb
LANGUAGE sql SET search_path = pg_catalog, pg_temp AS $$
    SELECT jsonb_build_object('state_version', r.state_version, 'next_step', r.next_step,
                              'checkpoint_text', r.checkpoint_text, 'context_ids', r.context_ids)
$$;
REVOKE ALL ON FUNCTION public.ai_snapshot(public.ai_runs) FROM PUBLIC;

-- The only transition from 002: a checked answer means analyze already finished.
-- Do not accept replacement answer text, source IDs or an arbitrary version from a worker.
CREATE FUNCTION public.ai_migrate(id text, ticket uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    PERFORM public.ai_lock(id, ticket);
    UPDATE public.ai_runs r SET original_checkpoint = public.ai_snapshot(r),
        state_version = 2, next_step = coalesce(next_step, 'publish')
    WHERE run_id = id AND agent_id = 'analyst' AND state_version = 1
      AND original_checkpoint IS NULL AND context_ids[cardinality(context_ids)] = message_id
      AND ((next_step IS NULL AND checkpoint_text IS NOT NULL)
        OR (next_step = 'analyze' AND checkpoint_text IS NULL));
    -- Retrying a committed upgrade under this lease is a read, not another event.
    RETURN FOUND OR EXISTS (
        SELECT 1 FROM public.ai_runs WHERE run_id = id AND state_version = 2
          AND original_checkpoint IS NOT NULL AND next_step IN ('analyze', 'publish')
    );
END;
$$;
REVOKE ALL ON FUNCTION public.ai_migrate(text, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.ai_migrate(text, uuid) TO ai_worker;

CREATE OR REPLACE FUNCTION public.ai_save(
    id text, ticket uuid, answer text, version integer, inputs text[]
) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    PERFORM public.ai_lock(id, ticket);
    UPDATE public.ai_runs SET checkpoint_text = answer, state_version = version, context_ids = inputs,
        next_step = CASE WHEN version = 2 THEN 'publish' END
    WHERE run_id = id AND checkpoint_text IS NULL AND answer IS NOT NULL
      AND ((state_version IS NULL AND next_step IS NULL AND context_ids IS NULL)
        OR (state_version = 2 AND version = 2 AND next_step = 'analyze' AND context_ids = inputs))
      AND version IN (1, 2) AND provider_calls > 0 AND inputs[cardinality(inputs)] = message_id;
    IF NOT FOUND THEN
        RAISE check_violation;
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION public.ai_finish(id text, ticket uuid, failure text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    PERFORM public.ai_lock(id, ticket);
    UPDATE public.ai_runs r SET
        status = CASE WHEN failure IS NULL THEN 'succeeded' ELSE 'failed' END,
        result_text = CASE WHEN failure IS NULL THEN checkpoint_text END,
        error_code = failure,
        original_checkpoint = CASE WHEN failure = 'STATE_MIGRATION_FAILED'
            THEN coalesce(original_checkpoint, public.ai_snapshot(r)) ELSE original_checkpoint END,
        context_ids = CASE WHEN failure IS NULL THEN context_ids END,
        checkpoint_text = NULL, next_step = NULL, lease_key = NULL, lease_until = NULL
    WHERE run_id = id AND (failure IS NOT NULL OR (checkpoint_text IS NOT NULL AND (
        (state_version = 1 AND next_step IS NULL) OR (state_version = 2 AND next_step = 'publish')
    )));
    IF NOT FOUND THEN
        RAISE check_violation;
    END IF;
END;
$$;
