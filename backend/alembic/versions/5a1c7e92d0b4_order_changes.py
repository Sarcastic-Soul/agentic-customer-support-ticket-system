"""order changes: product variants, payment methods, item changes, addresses

Revision ID: 5a1c7e92d0b4
Revises: 3b7d2c9a41f0
Create Date: 2026-12-02 22:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '5a1c7e92d0b4'
down_revision: Union[str, Sequence[str], None] = '3b7d2c9a41f0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('orders', sa.Column('modifiable_until', sa.DateTime(timezone=True), nullable=True))
    op.add_column('orders', sa.Column('items_modified_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        'customers',
        sa.Column('default_address', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )

    op.create_table('product_variants',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('sku', sa.String(), nullable=False),
    sa.Column('product_code', sa.String(), nullable=False),
    sa.Column('product_name', sa.String(), nullable=False),
    sa.Column('options', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('price', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('available', sa.Boolean(), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('sku')
    )
    op.create_index('ix_product_variants_product_code', 'product_variants', ['product_code'])

    op.create_table('payment_methods',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('customer_id', sa.Integer(), nullable=False),
    sa.Column('ref', sa.String(), nullable=False),
    sa.Column('kind', sa.String(), nullable=False),
    sa.Column('label', sa.String(), nullable=True),
    sa.Column('balance', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.ForeignKeyConstraint(['customer_id'], ['customers.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('ref')
    )
    op.create_index('ix_payment_methods_customer_id', 'payment_methods', ['customer_id'])

    op.create_table('order_item_changes',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('order_id', sa.Integer(), nullable=False),
    sa.Column('ticket_id', sa.Integer(), nullable=True),
    sa.Column('kind', sa.String(), nullable=False),
    sa.Column('old_sku', sa.String(), nullable=False),
    sa.Column('new_sku', sa.String(), nullable=False),
    sa.Column('old_price', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('new_price', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('payment_method_ref', sa.String(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['order_id'], ['orders.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['ticket_id'], ['tickets.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_order_item_changes_order_id', 'order_item_changes', ['order_id'])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_order_item_changes_order_id', table_name='order_item_changes')
    op.drop_table('order_item_changes')
    op.drop_index('ix_payment_methods_customer_id', table_name='payment_methods')
    op.drop_table('payment_methods')
    op.drop_index('ix_product_variants_product_code', table_name='product_variants')
    op.drop_table('product_variants')
    op.drop_column('customers', 'default_address')
    op.drop_column('orders', 'items_modified_at')
    op.drop_column('orders', 'modifiable_until')
