import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict

from app.goals.schemas import GoalResponse
from app.investments.schemas import InvestmentSummary as InvestmentSummary
from app.recurring_charges.schemas import RecurringChargeResponse
from app.transactions.schemas import TransactionResponse


class AccountSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    iban: str | None
    name: str | None
    bank_name: str
    bank_logo: str | None
    balance: Decimal | None
    currency: str
    # In the currency of the dashboard. None without a balance or an exchange rate.
    converted_balance: Decimal | None


class DashboardResponse(BaseModel):
    total_balance: Decimal
    reserved_for_goals: Decimal = Decimal("0")
    available_balance: Decimal = Decimal("0")
    currency: str
    accounts: list[AccountSummary]
    recent_transactions: list[TransactionResponse]
    last_synced_at: datetime | None
    upcoming_charges: list[RecurringChargeResponse] = []
    active_goal: GoalResponse | None = None
    investments: InvestmentSummary | None = None
    net_worth: Decimal
    # Without an exchange rate, so their amounts are missing from the totals.
    unconverted_currencies: list[str]
