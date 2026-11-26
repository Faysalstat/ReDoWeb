"""phase2 foundations (new-site projects, wizard drafts, image batches)

Additive only (docs/phase2-implementation-plan.md, M1):
- projects.kind ('redesign' | 'new'), server default backfills every row;
- projects.source_url drops NOT NULL (a new site may have no domain);
- projects.brand_draft_id -> project_drafts.id (audit);
- new tables project_drafts (one active draft per user per kind, via a
  partial unique index) and image_batches.
submission_logs.url stays NOT NULL.

Downgrade note: restoring NOT NULL on projects.source_url fails if any
"new" project without a domain exists by then -- delete or fill those
rows first.

Revision ID: 2851f1f6b786
Revises: e7b1c4d9a2f6
Create Date: 2026-11-27 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '2851f1f6b786'
down_revision: Union[str, Sequence[str], None] = 'e7b1c4d9a2f6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'projects',
        sa.Column('kind', sa.String(length=16), nullable=False, server_default='redesign'),
    )
    op.alter_column('projects', 'source_url', existing_type=sa.Text(), nullable=True)

    op.create_table(
        'project_drafts',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('kind', sa.String(length=24), nullable=False),
        sa.Column(
            'answers', postgresql.JSONB(astext_type=sa.Text()), nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column('free_batches_used', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('paid_batches_used', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('selected_logo', sa.Text(), nullable=True),
        sa.Column('selected_hero', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('submitted_project_id', sa.UUID(), nullable=True),
        sa.ForeignKeyConstraint(['user_id'], ['users.id']),
        sa.ForeignKeyConstraint(['submitted_project_id'], ['projects.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'uq_project_drafts_active_user_kind',
        'project_drafts',
        ['user_id', 'kind'],
        unique=True,
        postgresql_where=sa.text('submitted_project_id IS NULL'),
    )

    # projects <-> project_drafts is circular, so this FK is added only
    # once project_drafts exists.
    op.add_column('projects', sa.Column('brand_draft_id', sa.UUID(), nullable=True))
    op.create_foreign_key(
        'fk_projects_brand_draft_id', 'projects', 'project_drafts', ['brand_draft_id'], ['id']
    )

    op.create_table(
        'image_batches',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('draft_id', sa.UUID(), nullable=True),
        sa.Column('project_id', sa.UUID(), nullable=True),
        sa.Column('role', sa.String(length=16), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('is_free', sa.Boolean(), nullable=False),
        sa.Column('charged_credits', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('candidates', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['user_id'], ['users.id']),
        sa.ForeignKeyConstraint(['draft_id'], ['project_drafts.id']),
        sa.ForeignKeyConstraint(['project_id'], ['projects.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'ix_image_batches_user_id_created_at', 'image_batches', ['user_id', 'created_at']
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_image_batches_user_id_created_at', table_name='image_batches')
    op.drop_table('image_batches')

    op.drop_constraint('fk_projects_brand_draft_id', 'projects', type_='foreignkey')
    op.drop_column('projects', 'brand_draft_id')

    op.drop_index('uq_project_drafts_active_user_kind', table_name='project_drafts')
    op.drop_table('project_drafts')

    op.alter_column('projects', 'source_url', existing_type=sa.Text(), nullable=False)
    op.drop_column('projects', 'kind')
