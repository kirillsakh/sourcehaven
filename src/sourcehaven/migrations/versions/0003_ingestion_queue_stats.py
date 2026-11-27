"""Add the function that reports how many ingestion jobs wait or run, and how old the oldest is.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-27
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FUNCTION_SIGNATURE: str = "sourcehaven_ingestion_queue_stats(timestamptz)"

# Jobs of every owner are counted, which is why this runs as the maintenance role like the claim
# function. It returns counts and an age only, never an id or an owner. Table names are
# schema-qualified for the same reason as in the baseline functions.
CREATE_QUEUE_STATS: str = """
CREATE FUNCTION sourcehaven_ingestion_queue_stats(p_now timestamptz)
RETURNS TABLE(state text, jobs bigint, oldest_age_seconds double precision)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public
AS $$
  SELECT s.state,
         count(j.id),
         COALESCE(GREATEST(EXTRACT(EPOCH FROM p_now - min(j.created_at)), 0), 0)::double precision
  FROM (VALUES ('queued'), ('running')) AS s(state)
  LEFT JOIN public.ingestion_jobs AS j
    ON (s.state = 'queued' AND j.status IN ('queued', 'retry'))
    OR (s.state = 'running' AND j.status = 'running')
  GROUP BY s.state
$$
"""


def upgrade() -> None:
    op.execute(CREATE_QUEUE_STATS)
    op.execute(f"ALTER FUNCTION {FUNCTION_SIGNATURE} OWNER TO sourcehaven_maintenance")
    # Functions are executable by PUBLIC by default.
    op.execute(f"REVOKE ALL ON FUNCTION {FUNCTION_SIGNATURE} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {FUNCTION_SIGNATURE} TO sourcehaven_app")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION {FUNCTION_SIGNATURE}")
