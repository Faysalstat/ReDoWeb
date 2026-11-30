"""trusted companies

Admin-managed logos for client-ng's "Trusted by leading companies" footer
strip. Starts empty: the old hardcoded placeholder logos (SVG/ICO files in
client-ng's assets) can't pass the upload re-encoder, so an admin uploads
real ones. The strip is hidden while the table is empty.

Revision ID: a3f7c1e9d5b2
Revises: ce82fdaaeb00
Create Date: 2026-11-30 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a3f7c1e9d5b2'
down_revision: Union[str, Sequence[str], None] = 'ce82fdaaeb00'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'trusted_companies',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('name', sa.String(length=80), nullable=False),
        sa.Column('logo_filename', sa.String(length=64), nullable=False),
        sa.Column('sort_order', sa.Integer(), nullable=False),
        sa.Column('updated_by_admin_id', sa.UUID(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['updated_by_admin_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('trusted_companies')
