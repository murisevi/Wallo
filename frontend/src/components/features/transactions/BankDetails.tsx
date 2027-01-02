'use client';

import type { Transaction } from '@/types';
import { ConvertedAmount } from '@/components/features/amounts';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { NO_CATEGORY_LABEL } from '@/lib/categories';
import { maskIban } from '@/lib/format';
import { activeRefund, refundLabel } from '@/lib/refunds';
import { activeTransfer } from '@/lib/transfers';
import { formatDay } from './format-day';

function formatTransactionStatus({ status, is_cancelled }: Transaction): string {
  if (is_cancelled) return 'Cancelada';
  if (status === 'BOOK') return 'Contabilizada';
  if (status === 'PDNG') return 'Pendiente';
  return status;
}

function formatCategorizationMethod(method: Transaction['categorization_method']): string {
  if (method === 'rule_based') return 'Regla directa';
  if (method === 'merchant_map') return 'Mapa de comercio';
  if (method === 'mcc') return 'Código comercio';
  if (method === 'global_dict') return 'Diccionario';
  if (method === 'keyword_rule') return 'Regla semántica';
  if (method === 'merchant_profile') return 'Ficha del comercio';
  if (method === 'manual') return 'Manual';
  return 'Sin método';
}

function formatSuggestionMethod(method: Transaction['suggested_categorization_method']): string {
  if (method === 'keyword_suggested') return 'Sugerencia semántica';
  if (method === 'merchant_suggested') return 'Sugerencia por la ficha del comercio';
  return 'Sin sugerencia';
}

function DetailItem({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div>
      <dt className="text-[10px] font-bold uppercase tracking-widest text-[#9ca3af]">
        {label}
      </dt>
      <dd className="mt-1 break-words text-sm font-medium text-[#303333]">
        {value || '—'}
      </dd>
    </div>
  );
}

interface BankDetailsProps {
  transaction: Transaction;
  className?: string;
}

/** Everything that the bank said of a movement, and how Wallo sorted it. */
export function BankDetails({ transaction: txn, className = '' }: BankDetailsProps) {
  const { hidden, sentence } = useAmountText();
  const transfer = activeTransfer(txn);
  const refund = activeRefund(txn);
  const isCredit = txn.credit_debit_indicator === 'CRDT';
  const hasEuroAmount = txn.currency !== 'EUR' && txn.amount_eur !== null;
  const confidenceLabel =
    txn.confidence_score != null ? `${Math.round(txn.confidence_score * 100)}%` : '—';
  const categoryName = txn.category_display_name ?? txn.category_name;
  const shownCategory = txn.is_cancelled
    ? 'Cancelado'
    : refund
      ? refundLabel(refund)
      : transfer
        ? 'Traspaso'
        : (categoryName ?? NO_CATEGORY_LABEL);
  const suggestedName = txn.suggested_category_display_name ?? txn.suggested_category_name;
  const suggestionLabel = suggestedName
    ? `${sentence(suggestedName)}${
        txn.suggested_confidence_score != null
          ? ` (${Math.round(txn.suggested_confidence_score * 100)}%)`
          : ''
      }`
    : '—';

  return (
    <dl className={`grid gap-x-8 gap-y-4 ${className}`}>
      <DetailItem
        label="Descripción completa"
        value={txn.description ? sentence(txn.description) : null}
      />
      <DetailItem
        label="Acreedor"
        value={txn.creditor_name ? sentence(txn.creditor_name) : null}
      />
      <DetailItem
        label="Deudor"
        value={txn.debtor_name ? sentence(txn.debtor_name) : null}
      />
      <DetailItem
        label="IBAN"
        value={hidden ? maskIban(txn.account_iban) : txn.account_iban}
      />
      <DetailItem label="Fecha operación" value={formatDay(txn.date)} />
      <DetailItem label="Fecha valor" value={formatDay(txn.value_date)} />
      <DetailItem label="Estado" value={formatTransactionStatus(txn)} />
      <DetailItem
        label="Tipo"
        value={isCredit ? 'Ingreso (CRDT)' : 'Cargo (DBIT)'}
      />
      <DetailItem label="Categoría" value={sentence(shownCategory)} />
      <DetailItem label="Sugerencia" value={suggestionLabel} />
      <DetailItem
        label="Método sugerencia"
        value={formatSuggestionMethod(txn.suggested_categorization_method)}
      />
      <DetailItem
        label="Categorización"
        value={formatCategorizationMethod(txn.categorization_method)}
      />
      <DetailItem label="Confianza" value={confidenceLabel} />
      <DetailItem label="Referencia banco" value={txn.entry_reference && sentence(txn.entry_reference)} />
      <DetailItem label="Código banco" value={txn.bank_transaction_code && sentence(txn.bank_transaction_code)} />
      <DetailItem label="Moneda" value={txn.currency} />
      {hasEuroAmount && (
        <DetailItem
          label="Importe en euros"
          value={
            <ConvertedAmount
              held={txn.currency}
              converted={txn.amount_eur}
              currency="EUR"
            />
          }
        />
      )}
    </dl>
  );
}
