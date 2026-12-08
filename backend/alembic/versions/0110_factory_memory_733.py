"""factory project memory (#733)

Revision ID: 0110
Revises: 0109
Create Date: 2026-12-08 20:10:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0110"
down_revision: str | Sequence[str] | None = "0109"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "factory_memory",
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("source_ref", sa.String(length=200), nullable=False),
        sa.Column("audience", sa.String(length=8), nullable=False),
        sa.Column("tainted", sa.Boolean(), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("agent_id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["factory_project.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "kind", "content_hash", name="uq_factory_memory_content"),
    )
    op.create_index(op.f("ix_factory_memory_agent_id"), "factory_memory", ["agent_id"], unique=False)
    op.create_index(op.f("ix_factory_memory_project_id"), "factory_memory", ["project_id"], unique=False)
    op.create_index(op.f("ix_factory_memory_tenant_id"), "factory_memory", ["tenant_id"], unique=False)
    op.create_index(
        "ix_factory_memory_project_created",
        "factory_memory",
        ["project_id", sa.literal_column("created_at DESC"), sa.literal_column("id DESC")],
        unique=False,
    )
    op.create_index(
        "ix_factory_memory_fts",
        "factory_memory",
        [sa.literal_column("to_tsvector('english', content)")],
        unique=False,
        postgresql_using="gin",
    )

    from superaide.db.rls import enable

    enable(op.get_bind(), ("factory_memory",))


def downgrade() -> None:
    """Downgrade schema."""
    from superaide.db.rls import disable

    disable(op.get_bind(), ("factory_memory",))
    op.drop_index("ix_factory_memory_fts", table_name="factory_memory", postgresql_using="gin")
    op.drop_index("ix_factory_memory_project_created", table_name="factory_memory")
    op.drop_index(op.f("ix_factory_memory_tenant_id"), table_name="factory_memory")
    op.drop_index(op.f("ix_factory_memory_project_id"), table_name="factory_memory")
    op.drop_index(op.f("ix_factory_memory_agent_id"), table_name="factory_memory")
    op.drop_table("factory_memory")
