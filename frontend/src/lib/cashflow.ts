import type { CashflowResponse } from '@/types/reports';

export const CENTER_ID = 'center_flujo';
export const CENTER_COLOR = '#5D6D7E';
export const DEFAULT_EXPENSE_COLOR = '#95A5A6';

const REFUND_UNASSIGNED_COLOR = '#84CC16';
const INVESTED_COLOR = '#0F766E';
const LEFT_IN_ACCOUNTS_COLOR = '#15803D';
const FROM_SAVINGS_COLOR = '#D97706';

const MAX_CATEGORIES = 8;
const MIN_CATEGORY_PCT = 0.015;

export interface CashflowGraphNode {
  id: string;
  label: string;
  amount: number;
  column: 'left' | 'center' | 'right';
  color: string;
}

export interface CashflowGraphLink {
  source: string;
  target: string;
  value: number;
}

export interface CashflowGraph {
  nodes: CashflowGraphNode[];
  links: CashflowGraphLink[];
}

interface FlowEntry {
  id: string;
  label: string;
  cents: number;
  color: string;
}

function toCents(value: string | undefined): number {
  return Math.round(Number(value ?? 0) * 100);
}

function sumCents(items: FlowEntry[]): number {
  return items.reduce((total, item) => total + item.cents, 0);
}

/**
 * Keep the main categories and group the small ones into "Resto (N categorías)".
 * Never drops a cent and never groups a single item.
 */
function mergeSmallCategories(
  items: FlowEntry[],
  totalCents: number,
  restId: string,
): FlowEntry[] {
  const main: FlowEntry[] = [];
  const small: FlowEntry[] = [];
  for (const [index, item] of items.entries()) {
    if (index < MAX_CATEGORIES && item.cents / totalCents >= MIN_CATEGORY_PCT) {
      main.push(item);
    } else {
      small.push(item);
    }
  }
  if (small.length < 2) return items;
  return [
    ...main,
    {
      id: restId,
      label: `Resto (${small.length} categorías)`,
      cents: sumCents(small),
      color: DEFAULT_EXPENSE_COLOR,
    },
  ];
}

/**
 * Build the balanced 3-column Sankey graph at real scale (Rule 5.2).
 *
 * Positive entries stay on their natural side; negative entries (refund-heavy
 * expense categories, net investment withdrawals, deficit) and unassigned refunds
 * move to the opposite side so left, center and right always add up identically.
 */
export function buildCashflowGraph(data: CashflowResponse): CashflowGraph | null {
  const leftCategories: FlowEntry[] = [];
  const rightCategories: FlowEntry[] = [];

  for (const item of data.income) {
    const cents = toCents(item.amount);
    if (cents > 0) {
      leftCategories.push({
        id: `income_${item.category_id ?? 'uncategorized'}`,
        label: item.label,
        cents,
        color: item.color || DEFAULT_EXPENSE_COLOR,
      });
    } else if (cents < 0) {
      rightCategories.push({
        id: `income_adj_${item.category_id ?? 'uncategorized'}`,
        label: item.label,
        cents: -cents,
        color: item.color || DEFAULT_EXPENSE_COLOR,
      });
    }
  }

  for (const item of data.expenses) {
    const cents = toCents(item.amount);
    if (cents > 0) {
      rightCategories.push({
        id: `cat_${item.category_id ?? 'uncategorized'}`,
        label: item.label,
        cents,
        color: item.color || DEFAULT_EXPENSE_COLOR,
      });
    } else if (cents < 0) {
      leftCategories.push({
        id: `refund_cat_${item.category_id ?? 'uncategorized'}`,
        label: `Devolución: ${item.label}`,
        cents: -cents,
        color: item.color || DEFAULT_EXPENSE_COLOR,
      });
    }
  }

  const unassignedCents = toCents(data.unassigned_refunds);
  if (unassignedCents > 0) {
    leftCategories.push({
      id: 'unassigned_refunds',
      label: 'Devoluciones sin asignar',
      cents: unassignedCents,
      color: REFUND_UNASSIGNED_COLOR,
    });
  } else if (unassignedCents < 0) {
    rightCategories.push({
      id: 'unassigned_refunds',
      label: 'Devoluciones sin asignar',
      cents: -unassignedCents,
      color: REFUND_UNASSIGNED_COLOR,
    });
  }

  leftCategories.sort((a, b) => b.cents - a.cents);
  rightCategories.sort((a, b) => b.cents - a.cents);

  const leftStructural: FlowEntry[] = [];
  const rightStructural: FlowEntry[] = [];

  const investedCents = toCents(data.invested);
  if (investedCents > 0) {
    rightStructural.push({
      id: 'invested',
      label: 'Invertido',
      cents: investedCents,
      color: INVESTED_COLOR,
    });
  } else if (investedCents < 0) {
    leftStructural.push({
      id: 'investment_withdrawal',
      label: 'Retirada de inversión',
      cents: -investedCents,
      color: INVESTED_COLOR,
    });
  }

  const leftInAccountsCents = toCents(data.left_in_accounts);
  if (leftInAccountsCents > 0) {
    rightStructural.push({
      id: 'left_in_accounts',
      label: 'Queda en cuentas',
      cents: leftInAccountsCents,
      color: LEFT_IN_ACCOUNTS_COLOR,
    });
  } else if (leftInAccountsCents < 0) {
    leftStructural.push({
      id: 'from_savings',
      label: 'De tus ahorros',
      cents: -leftInAccountsCents,
      color: FROM_SAVINGS_COLOR,
    });
  }

  const leftTotalCents = sumCents(leftCategories) + sumCents(leftStructural);
  const rightTotalCents = sumCents(rightCategories) + sumCents(rightStructural);
  if (leftTotalCents === 0 || rightTotalCents === 0) return null;

  const totalCents = leftTotalCents;
  const left = [
    ...mergeSmallCategories(leftCategories, totalCents, 'small_income'),
    ...leftStructural,
  ];
  const right = [
    ...mergeSmallCategories(rightCategories, totalCents, 'small_expenses'),
    ...rightStructural,
  ];

  const nodes: CashflowGraphNode[] = [
    ...left.map((item) => ({
      id: item.id,
      label: item.label,
      amount: item.cents / 100,
      column: 'left' as const,
      color: item.color,
    })),
    {
      id: CENTER_ID,
      label: 'Flujo de caja',
      amount: totalCents / 100,
      column: 'center' as const,
      color: CENTER_COLOR,
    },
    ...right.map((item) => ({
      id: item.id,
      label: item.label,
      amount: item.cents / 100,
      column: 'right' as const,
      color: item.color,
    })),
  ];

  const links: CashflowGraphLink[] = [
    ...left.map((item) => ({
      source: item.id,
      target: CENTER_ID,
      value: item.cents / 100,
    })),
    ...right.map((item) => ({
      source: CENTER_ID,
      target: item.id,
      value: item.cents / 100,
    })),
  ];

  return { nodes, links };
}
