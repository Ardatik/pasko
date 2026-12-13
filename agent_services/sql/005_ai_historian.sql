-- After 004, once as ai_owner. review_pending is an immutable event, not a
-- mutable queue flag. Its receipt and retry budget live outside the revision.
CREATE TABLE public.ai_summary_reviews (
    profile_id text COLLATE "C" NOT NULL,
    dialog_id text COLLATE "C" NOT NULL,
    agent_id text COLLATE "C" NOT NULL,
    revision bigint NOT NULL,
    attempt smallint NOT NULL CHECK (attempt BETWEEN 1 AND 2),
    bases jsonb NOT NULL CHECK (bases ? agent_id AND bases->agent_id = to_jsonb(revision)),
    source_runs text[] COLLATE "C" NOT NULL CHECK (cardinality(source_runs) > 0),
    outcome text NOT NULL DEFAULT 'started' CHECK (outcome IN
        ('started','failed','inaccessible','invalid','stale','checked','corrected')),
    PRIMARY KEY (profile_id,dialog_id,agent_id,revision,attempt),
    FOREIGN KEY (profile_id,dialog_id,agent_id,revision)
        REFERENCES public.ai_local_summaries(profile_id,dialog_id,agent_id,revision)
);
GRANT SELECT, INSERT (profile_id,dialog_id,agent_id,revision,attempt,bases,source_runs),
      UPDATE (outcome) ON public.ai_summary_reviews TO ai_worker;

-- Only the latest local event per agent matters. Earlier local revisions are
-- cumulative; a historian's own publication must never create another job.
CREATE VIEW public.ai_review_heads WITH (security_invoker = true) AS
SELECT s.*, coalesce(r.attempt,0) AS attempts,
       (r.attempt IS NULL OR (r.attempt < 2 AND r.outcome NOT IN ('checked','corrected'))) AS due
FROM (
    SELECT DISTINCT ON (profile_id,dialog_id,agent_id) *
    FROM public.ai_local_summaries WHERE review_pending
    ORDER BY profile_id,dialog_id,agent_id,revision DESC
) s LEFT JOIN LATERAL (
    SELECT attempt,outcome FROM public.ai_summary_reviews
    WHERE (profile_id,dialog_id,agent_id,revision) =
          (s.profile_id,s.dialog_id,s.agent_id,s.revision)
    ORDER BY attempt DESC LIMIT 1
) r ON true;
GRANT SELECT ON public.ai_review_heads TO ai_worker;

-- Keep 004's restricted grants and quotation trigger for local writes. Only
-- the correction view can supply facts. The invoker must still see every pair.
CREATE OR REPLACE TRIGGER ai_fill_local_summary BEFORE INSERT ON public.ai_local_summaries
    FOR EACH ROW WHEN (NEW.review_pending) EXECUTE FUNCTION public.ai_fill_local_summary();
CREATE VIEW public.ai_corrections AS
    SELECT profile_id,dialog_id,agent_id,previous,facts,review_pending
    FROM public.ai_local_summaries WHERE NOT review_pending WITH CHECK OPTION;
GRANT INSERT ON public.ai_corrections TO ai_worker;

CREATE FUNCTION public.ai_check_correction() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    receipt public.ai_summary_reviews%ROWTYPE;
    visible text[];
BEGIN
    SELECT * INTO STRICT receipt FROM public.ai_summary_reviews
    WHERE (profile_id,dialog_id,agent_id,revision) =
          (NEW.profile_id,NEW.dialog_id,NEW.agent_id,NEW.previous)
      AND outcome = 'started' ORDER BY attempt DESC LIMIT 1;
    SELECT through_position,covered_runs INTO STRICT NEW.through_position,NEW.covered_runs
    FROM public.ai_local_summaries
    WHERE (profile_id,dialog_id,agent_id,revision) =
          (NEW.profile_id,NEW.dialog_id,NEW.agent_id,NEW.previous) AND review_pending;
    NEW.revision := NEW.previous + 1;
    SELECT array_agg(v.run_id ORDER BY v.run_id) INTO visible
    FROM public.ai_review_heads h
    JOIN public.ai_visible_events v USING (profile_id,dialog_id,agent_id)
    WHERE (h.profile_id,h.dialog_id) = (NEW.profile_id,NEW.dialog_id)
      AND receipt.bases->h.agent_id = to_jsonb(h.revision)
      AND v.run_id = ANY(h.covered_runs) AND v.reply_position <= h.through_position;
    IF visible IS DISTINCT FROM receipt.source_runs OR NOT (visible @> NEW.covered_runs)
       OR NOT EXISTS (SELECT 1 FROM jsonb_array_elements(NEW.facts)) THEN
        RAISE EXCEPTION 'Stale or inaccessible review' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.ai_check_correction() FROM PUBLIC;
CREATE TRIGGER ai_check_correction BEFORE INSERT ON public.ai_local_summaries
    FOR EACH ROW WHEN (NOT NEW.review_pending) EXECUTE FUNCTION public.ai_check_correction();
