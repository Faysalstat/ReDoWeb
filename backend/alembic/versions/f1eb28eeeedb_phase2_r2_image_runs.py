"""phase2 R2: post-purchase image runs and brand image selections

Additive only (docs/phase2-implementation-plan.md, "M3 (R2)"):
- image_batches gains tier, run_number, quoted_credits (all nullable; older
  rows have none) and an index on (project_id, tier, run_number) for
  "runs for (project, tier)" lookups and counting succeeded runs;
- new table brand_image_selections, one row per (project_id, tier, role).

Revision ID: f1eb28eeeedb
Revises: 2851f1f6b786
Create Date: 2026-11-28 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'f1eb28eeeedb'
down_revision: Union[str, Sequence[str], None] = '2851f1f6b786'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('image_batches', sa.Column('tier', sa.String(length=32), nullable=True))
    op.add_column('image_batches', sa.Column('run_number', sa.Integer(), nullable=True))
    op.add_column('image_batches', sa.Column('quoted_credits', sa.Integer(), nullable=True))
    op.create_index(
        'ix_image_batches_project_tier_run',
        'image_batches',
        ['project_id', 'tier', 'run_number'],
    )

    op.create_table(
        'brand_image_selections',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('project_id', sa.UUID(), nullable=False),
        sa.Column('tier', sa.String(length=32), nullable=False),
        sa.Column('role', sa.String(length=16), nullable=False),
        sa.Column('batch_id', sa.UUID(), nullable=True),
        sa.Column('candidate_id', sa.String(length=64), nullable=True),
        sa.Column('original_ref', sa.Text(), nullable=True),
        sa.Column('details', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('version', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('applied_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['project_id'], ['projects.id']),
        sa.ForeignKeyConstraint(['batch_id'], ['image_batches.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint(
            'project_id', 'tier', 'role', name='uq_brand_image_selections_project_tier_role'
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('brand_image_selections')

    op.drop_index('ix_image_batches_project_tier_run', table_name='image_batches')
    op.drop_column('image_batches', 'quoted_credits')
    op.drop_column('image_batches', 'run_number')
    op.drop_column('image_batches', 'tier')
