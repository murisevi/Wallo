"""add investments

Revision ID: aea88ada87db
Revises: 3c4d5e6f7a8b
Create Date: 2026-12-26 17:10:55.455294

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'aea88ada87db'
down_revision: Union[str, None] = '3c4d5e6f7a8b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('benchmark_prices',
    sa.Column('id', sa.Uuid(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('symbol', sa.String(length=20), nullable=False),
    sa.Column('price_date', sa.Date(), nullable=False),
    sa.Column('close', sa.Numeric(precision=20, scale=8), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_benchmark_prices')),
    sa.UniqueConstraint('symbol', 'price_date', name=op.f('uq_benchmark_prices_symbol'))
    )
    op.create_table('broker_connections',
    sa.Column('id', sa.Uuid(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('broker', sa.String(length=20), nullable=False),
    sa.Column('token_encrypted', sa.Text(), nullable=False),
    sa.Column('query_id', sa.String(length=20), nullable=False),
    sa.Column('token_expires_at', sa.Date(), nullable=True),
    sa.Column('status', sa.String(length=20), server_default='active', nullable=False),
    sa.Column('sync_status', sa.String(length=20), server_default='idle', nullable=False),
    sa.Column('sync_started_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_synced_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_report_date', sa.Date(), nullable=True),
    sa.Column('history_from', sa.Date(), nullable=True),
    sa.Column('history_complete', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('last_error_code', sa.Integer(), nullable=True),
    sa.Column('last_error_message', sa.String(length=300), nullable=True),
    sa.Column('empty_sections', sa.JSON(), server_default='[]', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("status IN ('active', 'error')", name=op.f('ck_broker_connections_status')),
    sa.CheckConstraint("sync_status IN ('idle', 'running')", name=op.f('ck_broker_connections_sync_status')),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_broker_connections_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_broker_connections')),
    sa.UniqueConstraint('user_id', 'broker', name=op.f('uq_broker_connections_user_id'))
    )
    op.create_table('investment_accounts',
    sa.Column('id', sa.Uuid(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('connection_id', sa.Uuid(), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('external_account_id', sa.String(length=50), nullable=False),
    sa.Column('alias', sa.String(length=200), nullable=True),
    sa.Column('account_type', sa.String(length=100), nullable=True),
    sa.Column('base_currency', sa.String(length=3), nullable=False),
    sa.Column('date_opened', sa.Date(), nullable=True),
    sa.Column('reported_twr', sa.Numeric(precision=12, scale=6), nullable=True),
    sa.Column('reported_twr_from', sa.Date(), nullable=True),
    sa.Column('reported_twr_to', sa.Date(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['connection_id'], ['broker_connections.id'], name=op.f('fk_investment_accounts_connection_id_broker_connections'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_investment_accounts_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_investment_accounts')),
    sa.UniqueConstraint('connection_id', 'external_account_id', name=op.f('uq_investment_accounts_connection_id'))
    )
    op.create_index(op.f('ix_investment_accounts_user_id'), 'investment_accounts', ['user_id'], unique=False)
    op.create_table('investment_cash_movements',
    sa.Column('id', sa.Uuid(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('account_id', sa.Uuid(), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('external_id', sa.String(length=50), nullable=True),
    sa.Column('report_date', sa.Date(), nullable=False),
    sa.Column('kind', sa.String(length=30), nullable=False),
    sa.Column('amount', sa.Numeric(precision=18, scale=6), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('fx_rate_to_base', sa.Numeric(precision=20, scale=8), nullable=False),
    sa.Column('conid', sa.String(length=20), nullable=True),
    sa.Column('symbol', sa.String(length=100), nullable=True),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('issuer_country', sa.String(length=10), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['account_id'], ['investment_accounts.id'], name=op.f('fk_investment_cash_movements_account_id_investment_accounts'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_investment_cash_movements_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_investment_cash_movements'))
    )
    op.create_index('ix_investment_cash_movements_account_id_report_date', 'investment_cash_movements', ['account_id', 'report_date'], unique=False)
    op.create_index(op.f('ix_investment_cash_movements_user_id'), 'investment_cash_movements', ['user_id'], unique=False)
    op.create_table('investment_dividend_accruals',
    sa.Column('id', sa.Uuid(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('account_id', sa.Uuid(), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('conid', sa.String(length=20), nullable=False),
    sa.Column('symbol', sa.String(length=100), nullable=False),
    sa.Column('description', sa.Text(), nullable=False),
    sa.Column('ex_date', sa.Date(), nullable=True),
    sa.Column('pay_date', sa.Date(), nullable=True),
    sa.Column('quantity', sa.Numeric(precision=20, scale=8), nullable=False),
    sa.Column('gross_amount', sa.Numeric(precision=18, scale=6), nullable=False),
    sa.Column('tax', sa.Numeric(precision=18, scale=6), nullable=False),
    sa.Column('net_amount', sa.Numeric(precision=18, scale=6), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('fx_rate_to_base', sa.Numeric(precision=20, scale=8), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['account_id'], ['investment_accounts.id'], name=op.f('fk_investment_dividend_accruals_account_id_investment_accounts'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_investment_dividend_accruals_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_investment_dividend_accruals'))
    )
    op.create_index(op.f('ix_investment_dividend_accruals_account_id'), 'investment_dividend_accruals', ['account_id'], unique=False)
    op.create_index(op.f('ix_investment_dividend_accruals_user_id'), 'investment_dividend_accruals', ['user_id'], unique=False)
    op.create_table('investment_fx_rates',
    sa.Column('id', sa.Uuid(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('account_id', sa.Uuid(), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('rate_date', sa.Date(), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('base_currency', sa.String(length=3), nullable=False),
    sa.Column('rate', sa.Numeric(precision=20, scale=8), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['account_id'], ['investment_accounts.id'], name=op.f('fk_investment_fx_rates_account_id_investment_accounts'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_investment_fx_rates_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_investment_fx_rates')),
    sa.UniqueConstraint('account_id', 'currency', 'rate_date', name=op.f('uq_investment_fx_rates_account_id'))
    )
    op.create_index(op.f('ix_investment_fx_rates_user_id'), 'investment_fx_rates', ['user_id'], unique=False)
    op.create_table('investment_nav_snapshots',
    sa.Column('id', sa.Uuid(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('account_id', sa.Uuid(), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('report_date', sa.Date(), nullable=False),
    sa.Column('total', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('cash', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('stocks', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('funds', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('bonds', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('options', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('crypto', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('accruals', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('other', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['account_id'], ['investment_accounts.id'], name=op.f('fk_investment_nav_snapshots_account_id_investment_accounts'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_investment_nav_snapshots_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_investment_nav_snapshots')),
    sa.UniqueConstraint('account_id', 'report_date', name=op.f('uq_investment_nav_snapshots_account_id'))
    )
    op.create_index(op.f('ix_investment_nav_snapshots_user_id'), 'investment_nav_snapshots', ['user_id'], unique=False)
    op.create_table('investment_positions',
    sa.Column('id', sa.Uuid(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('account_id', sa.Uuid(), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('report_date', sa.Date(), nullable=False),
    sa.Column('conid', sa.String(length=20), nullable=False),
    sa.Column('symbol', sa.String(length=100), nullable=False),
    sa.Column('description', sa.Text(), nullable=False),
    sa.Column('asset_class', sa.String(length=20), nullable=False),
    sa.Column('sub_category', sa.String(length=50), nullable=True),
    sa.Column('isin', sa.String(length=20), nullable=True),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('issuer_country', sa.String(length=10), nullable=True),
    sa.Column('listing_exchange', sa.String(length=50), nullable=True),
    sa.Column('quantity', sa.Numeric(precision=20, scale=8), nullable=False),
    sa.Column('multiplier', sa.Numeric(precision=20, scale=8), nullable=False),
    sa.Column('mark_price', sa.Numeric(precision=20, scale=8), nullable=False),
    sa.Column('position_value', sa.Numeric(precision=18, scale=6), nullable=False),
    sa.Column('cost_basis', sa.Numeric(precision=18, scale=6), nullable=False),
    sa.Column('unrealized_pnl', sa.Numeric(precision=18, scale=6), nullable=False),
    sa.Column('fx_rate_to_base', sa.Numeric(precision=20, scale=8), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['account_id'], ['investment_accounts.id'], name=op.f('fk_investment_positions_account_id_investment_accounts'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_investment_positions_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_investment_positions')),
    sa.UniqueConstraint('account_id', 'report_date', 'conid', name=op.f('uq_investment_positions_account_id'))
    )
    op.create_index(op.f('ix_investment_positions_user_id'), 'investment_positions', ['user_id'], unique=False)
    op.create_table('investment_trades',
    sa.Column('id', sa.Uuid(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('account_id', sa.Uuid(), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('external_id', sa.String(length=50), nullable=True),
    sa.Column('report_date', sa.Date(), nullable=False),
    sa.Column('traded_at', sa.DateTime(), nullable=True),
    sa.Column('conid', sa.String(length=20), nullable=False),
    sa.Column('symbol', sa.String(length=100), nullable=False),
    sa.Column('description', sa.Text(), nullable=False),
    sa.Column('asset_class', sa.String(length=20), nullable=False),
    sa.Column('side', sa.String(length=4), nullable=False),
    sa.Column('quantity', sa.Numeric(precision=20, scale=8), nullable=False),
    sa.Column('price', sa.Numeric(precision=20, scale=8), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('proceeds', sa.Numeric(precision=18, scale=6), nullable=False),
    sa.Column('commission', sa.Numeric(precision=18, scale=6), nullable=False),
    sa.Column('commission_currency', sa.String(length=3), nullable=False),
    sa.Column('taxes', sa.Numeric(precision=18, scale=6), nullable=False),
    sa.Column('realized_pnl', sa.Numeric(precision=18, scale=6), nullable=False),
    sa.Column('fx_rate_to_base', sa.Numeric(precision=20, scale=8), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['account_id'], ['investment_accounts.id'], name=op.f('fk_investment_trades_account_id_investment_accounts'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_investment_trades_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_investment_trades'))
    )
    op.create_index('ix_investment_trades_account_id_report_date', 'investment_trades', ['account_id', 'report_date'], unique=False)
    op.create_index(op.f('ix_investment_trades_user_id'), 'investment_trades', ['user_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_investment_trades_user_id'), table_name='investment_trades')
    op.drop_index('ix_investment_trades_account_id_report_date', table_name='investment_trades')
    op.drop_table('investment_trades')
    op.drop_index(op.f('ix_investment_positions_user_id'), table_name='investment_positions')
    op.drop_table('investment_positions')
    op.drop_index(op.f('ix_investment_nav_snapshots_user_id'), table_name='investment_nav_snapshots')
    op.drop_table('investment_nav_snapshots')
    op.drop_index(op.f('ix_investment_fx_rates_user_id'), table_name='investment_fx_rates')
    op.drop_table('investment_fx_rates')
    op.drop_index(op.f('ix_investment_dividend_accruals_user_id'), table_name='investment_dividend_accruals')
    op.drop_index(op.f('ix_investment_dividend_accruals_account_id'), table_name='investment_dividend_accruals')
    op.drop_table('investment_dividend_accruals')
    op.drop_index(op.f('ix_investment_cash_movements_user_id'), table_name='investment_cash_movements')
    op.drop_index('ix_investment_cash_movements_account_id_report_date', table_name='investment_cash_movements')
    op.drop_table('investment_cash_movements')
    op.drop_index(op.f('ix_investment_accounts_user_id'), table_name='investment_accounts')
    op.drop_table('investment_accounts')
    op.drop_table('broker_connections')
    op.drop_table('benchmark_prices')
