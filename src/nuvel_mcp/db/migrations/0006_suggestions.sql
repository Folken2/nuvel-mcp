-- Skill suggestions from remote callers (suggest_fix over HTTP; see
-- nuvel_mcp.suggestions). The text is a caller's, screened for contacts,
-- URLs and long numbers: rows go when expires_at passes (90 days), callers
-- only count their own, and nothing here is logged or relayed.
CREATE TABLE {schema}.suggestions (
    suggestion_id text PRIMARY KEY CHECK (suggestion_id ~ '^[0-9a-f]{32}$'),
    tenant        text,
    skill         text NOT NULL,
    severity      text NOT NULL,
    created_at    timestamptz NOT NULL,
    expires_at    timestamptz NOT NULL,
    record        jsonb NOT NULL
);
CREATE INDEX suggestions_skill_idx ON {schema}.suggestions (skill, created_at);
CREATE INDEX suggestions_expires_idx ON {schema}.suggestions (expires_at);

-- Row-level security, forced, with the one owner policy -- as 0002 does for
-- every table.
DO $$
DECLARE
    owner text;
BEGIN
    SELECT pg_get_userbyid(relowner) INTO owner
    FROM pg_class WHERE oid = '{schema}.suggestions'::regclass;
    ALTER TABLE {schema}.suggestions ENABLE ROW LEVEL SECURITY;
    ALTER TABLE {schema}.suggestions FORCE ROW LEVEL SECURITY;
    EXECUTE format('CREATE POLICY owner_all ON {schema}.suggestions TO %I '
                   'USING (true) WITH CHECK (true)', owner);
END $$;

REVOKE ALL ON {schema}.suggestions FROM PUBLIC;
