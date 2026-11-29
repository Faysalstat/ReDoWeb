"""phase2 T3.14: attribute image usage rows to their run

Additive only: token_usage_logs gains tier (String(32)) and run_number
(Integer), both nullable. Only the post-purchase image run task
(workers/tasks_images.py) fills them; every other usage row (generation,
blueprint review, SEO, brief) keeps them NULL, and older rows have none.

Revision ID: ce82fdaaeb00
Revises: f1eb28eeeedb
Create Date: 2026-11-29 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'ce82fdaaeb00'
down_revision: Union[str, Sequence[str], None] = 'f1eb28eeeedb'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('token_usage_logs', sa.Column('tier', sa.String(length=32), nullable=True))
    op.add_column('token_usage_logs', sa.Column('run_number', sa.Integer(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('token_usage_logs', 'run_number')
    op.drop_column('token_usage_logs', 'tier')
