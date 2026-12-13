-- Apply once after 003 as the AI owner. No access to Backend tables is required.
-- An event references its immutable input and result, not a second copy of the chat.
CREATE TABLE public.ai_agent_events (
    run_id text COLLATE "C" PRIMARY KEY REFERENCES public.ai_runs(run_id),
    profile_id text COLLATE "C" NOT NULL,
    dialog_id text COLLATE "C" NOT NULL,
    agent_id text COLLATE "C" NOT NULL,
    input_id text COLLATE "C" NOT NULL,
    action text NOT NULL DEFAULT 'answered' CHECK (action = 'answered'),
    facts jsonb NOT NULL,
    result_digest bytea NOT NULL,
    UNIQUE (profile_id, dialog_id, agent_id, input_id)
);

-- Preserve the 003 lease and checkpoint checks, but leave no direct path for
-- ai_worker to complete a run without its event. Only line offsets are accepted.
ALTER FUNCTION public.ai_finish(text, uuid, text) RENAME TO ai_set_result;
REVOKE EXECUTE ON FUNCTION public.ai_set_result(text, uuid, text) FROM ai_worker;
CREATE FUNCTION public.ai_finish(
    id text, ticket uuid, failure text,
    input_lines integer[] DEFAULT '{}', result_lines integer[] DEFAULT '{}'
) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    PERFORM public.ai_set_result(id, ticket, failure);
    IF failure IS NOT NULL THEN
        RETURN;
    END IF;
    INSERT INTO public.ai_agent_events
        (run_id, profile_id, dialog_id, agent_id, input_id, facts, result_digest)
    SELECT run_id, profile_id, dialog_id, agent_id, message_id,
           jsonb_build_object('input', input_lines, 'result', result_lines),
           sha256(convert_to(result_text, 'UTF8'))
    FROM public.ai_runs WHERE run_id = id;
END;
$$;
REVOKE ALL ON FUNCTION public.ai_finish(text, uuid, text, integer[], integer[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.ai_finish(text, uuid, text, integer[], integer[]) TO ai_worker;
GRANT SELECT ON public.ai_agent_events TO ai_worker;

CREATE TABLE public.ai_local_summaries (
    profile_id text COLLATE "C" NOT NULL,
    dialog_id text COLLATE "C" NOT NULL,
    agent_id text COLLATE "C" NOT NULL,
    revision bigint NOT NULL CHECK (revision > 0),
    previous bigint,
    through_position bigint NOT NULL CHECK (through_position > 0),
    covered_runs text[] COLLATE "C" NOT NULL CHECK (cardinality(covered_runs) > 0),
    facts jsonb NOT NULL CHECK (jsonb_typeof(facts) = 'array'),
    review_pending boolean NOT NULL DEFAULT true,
    PRIMARY KEY (profile_id, dialog_id, agent_id, revision),
    CHECK (previous IS NOT DISTINCT FROM nullif(revision - 1, 0)),
    FOREIGN KEY (profile_id, dialog_id, agent_id, previous)
        REFERENCES public.ai_local_summaries(profile_id, dialog_id, agent_id, revision)
);

-- Resolve a result link only against the matching published response. The invoker,
-- not ai_owner, has SELECT on the filtered Backend projection (PostgreSQL 15+).
CREATE VIEW public.ai_visible_events WITH (security_invoker = true) AS
SELECT e.profile_id, e.dialog_id, e.agent_id, e.run_id, e.input_id,
       u.position AS input_position, u.content AS question,
       a.message_id::text AS reply_id, a.position AS reply_position, a.content AS answer, e.facts
FROM public.ai_agent_events e
JOIN public.v_ai_messages_v1 u
  ON (u.profile_id,u.dialog_id,u.agent_id,u.run_id) = (e.profile_id,e.dialog_id,e.agent_id,e.run_id)
 AND u.message_id = e.input_id AND u.role = 'user'
JOIN public.v_ai_messages_v1 a
  ON (a.profile_id,a.dialog_id,a.agent_id,a.run_id) = (e.profile_id,e.dialog_id,e.agent_id,e.run_id)
 AND a.role = 'assistant' AND a.position > u.position
 AND sha256(convert_to(a.content, 'UTF8')) = e.result_digest;
GRANT SELECT ON public.ai_visible_events TO ai_worker;

-- Only scope, expected base and the exact frontier can be supplied. The database
-- derives every quotation and reference from the invoker's current projection.
CREATE FUNCTION public.ai_fill_local_summary() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    runs text[];
    boundary bigint;
    base text[];
    missing_line boolean;
BEGIN
    IF NEW.previous IS NOT NULL THEN
        SELECT covered_runs INTO STRICT base FROM public.ai_local_summaries
        WHERE (profile_id,dialog_id,agent_id,revision) =
              (NEW.profile_id,NEW.dialog_id,NEW.agent_id,NEW.previous);
    END IF;
    WITH visible AS MATERIALIZED (
        SELECT * FROM public.ai_visible_events
        WHERE (profile_id,dialog_id,agent_id) = (NEW.profile_id,NEW.dialog_id,NEW.agent_id)
    ), lines AS (
        SELECT v.run_id, s.message_id, s.pos, i.n::integer AS n,
               (string_to_array(s.body, E'\n'))[i.n::integer + 1] COLLATE "C" AS quote
        FROM visible v
        CROSS JOIN LATERAL (VALUES
            (v.input_id, v.input_position, v.question, v.facts->'input'),
            (v.reply_id, v.reply_position, v.answer, v.facts->'result')
        ) s(message_id,pos,body,offsets)
        CROSS JOIN LATERAL jsonb_array_elements_text(s.offsets) i(n)
    ), grouped AS (
        SELECT quote, min(pos) AS first_pos,
               (array_agg(n ORDER BY pos,n))[1] AS first_line,
               jsonb_agg(jsonb_build_array(run_id,message_id,n) ORDER BY pos,n) AS refs
        FROM lines GROUP BY quote
    )
    SELECT array_agg(run_id ORDER BY reply_position), max(reply_position),
           (SELECT coalesce(jsonb_agg(jsonb_build_object('text',quote,'sources',refs)
                   ORDER BY first_pos,first_line),'[]'::jsonb) FROM grouped),
           EXISTS (SELECT 1 FROM grouped WHERE quote IS NULL)
    INTO runs, boundary, NEW.facts, missing_line FROM visible;
    -- An extra delivery can precede this insert even without a competing writer.
    -- Skip only superseded snapshots; unknown / revoked runs must still fail closed.
    IF runs @> NEW.covered_runs AND cardinality(runs) > cardinality(NEW.covered_runs) THEN
        RETURN NULL;
    END IF;
    IF missing_line OR runs IS DISTINCT FROM NEW.covered_runs
       OR boundary IS DISTINCT FROM NEW.through_position
       OR (base IS NOT NULL AND (NOT runs @> base OR runs = base)) THEN
        RAISE EXCEPTION 'Stale or inaccessible local sources' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.ai_fill_local_summary() FROM PUBLIC;
CREATE TRIGGER ai_fill_local_summary BEFORE INSERT ON public.ai_local_summaries
    FOR EACH ROW EXECUTE FUNCTION public.ai_fill_local_summary();
GRANT SELECT, INSERT (profile_id,dialog_id,agent_id,revision,previous,through_position,covered_runs)
    ON public.ai_local_summaries TO ai_worker;
