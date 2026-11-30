"""phase2 R3/R4: logo brief and logo display prefs

Additive only (docs/phase2-workflow.md T10.1, FR-P2-56/67):
- new table brand_briefs, one row per project (brand_name, logo_idea);
- brand_image_selections gains logo_show_name (nullable bool, null = smart
  default) and logo_theme ("auto" | "light" | "dark", default "auto").

The settings (hero_generation_enabled, logo_engine, logo_model) are rows in
the existing cost_settings / ai_model_settings tables, so no schema change.

Revision ID: d0f821710a3c
Revises: a3f7c1e9d5b2
Create Date: 2026-11-30 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd0f821710a3c'
down_revision: Union[str, Sequence[str], None] = 'a3f7c1e9d5b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'brand_briefs',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('project_id', sa.UUID(), nullable=False),
        sa.Column('brand_name', sa.String(length=80), nullable=True),
        sa.Column('logo_idea', sa.Text(), nullable=True),
        sa.Column('updated_by_user_id', sa.UUID(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['project_id'], ['projects.id']),
        sa.ForeignKeyConstraint(['updated_by_user_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('project_id'),
    )

    op.add_column('brand_image_selections', sa.Column('logo_show_name', sa.Boolean(), nullable=True))
    op.add_column(
        'brand_image_selections',
        sa.Column('logo_theme', sa.String(length=8), nullable=False, server_default='auto'),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('brand_image_selections', 'logo_theme')
    op.drop_column('brand_image_selections', 'logo_show_name')

    op.drop_table('brand_briefs')
