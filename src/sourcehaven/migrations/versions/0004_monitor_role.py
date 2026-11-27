"""Add the sourcehaven_monitor role that lets the Postgres exporter read statistics.

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-27
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# pg_monitor reads statistics and settings, not table contents. No table privilege is granted,
# so row-level security never has to be bypassed for this role.
CREATE_ROLE: str = """
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'sourcehaven_monitor') THEN
    CREATE ROLE sourcehaven_monitor NOLOGIN; END IF;
END $$
"""

GRANT_CONNECT: str = """
DO $$ BEGIN
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO sourcehaven_monitor', current_database());
END $$
"""

REVOKE_CONNECT: str = """
DO $$ BEGIN
  EXECUTE format('REVOKE CONNECT ON DATABASE %I FROM sourcehaven_monitor', current_database());
END $$
"""


def upgrade() -> None:
    op.execute(CREATE_ROLE)
    op.execute("GRANT pg_monitor TO sourcehaven_monitor")
    op.execute(GRANT_CONNECT)


def downgrade() -> None:
    # The role stays: roles are cluster-wide, so another database may still use it.
    op.execute(REVOKE_CONNECT)
    op.execute("REVOKE pg_monitor FROM sourcehaven_monitor")
