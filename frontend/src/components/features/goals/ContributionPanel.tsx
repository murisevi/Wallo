'use client';

import { useState } from 'react';
import { X } from 'lucide-react';
import { AmountInput } from '@/components/features/amounts';
import { useAmountText } from '@/hooks/useHiddenAmounts';

interface ContributionPanelProps {
  onSubmit: (amount: number, note: string | null) => void;
  onCancel: () => void;
  isLoading?: boolean;
}

const QUICK_AMOUNTS = [10, 50, 100, 500];

export function ContributionPanel({
  onSubmit,
  onCancel,
  isLoading,
}: ContributionPanelProps) {
  const { coverField } = useAmountText();
  const [isWithdraw, setIsWithdraw] = useState(false);
  const [customAmount, setCustomAmount] = useState('');
  const [note, setNote] = useState('');

  function handleQuick(amount: number) {
    const final = isWithdraw ? -amount : amount;
    onSubmit(final, note.trim() || null);
  }

  function handleCustomSubmit() {
    const val = parseFloat(customAmount.replace(',', '.'));
    if (!val || val <= 0) return;
    const final = isWithdraw ? -val : val;
    onSubmit(final, note.trim() || null);
  }

  return (
    <fieldset
      disabled={isLoading}
      className={`mt-3 min-w-0 rounded-xl border-2 p-4 ${isWithdraw ? 'border-orange-300 bg-orange-50' : 'border-[#e8f0f8] bg-[#f8fafc]'}`}
    >
      <div className="mb-3 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <span className="text-sm font-medium text-[#303333]">
            {isWithdraw ? 'Liberar dinero' : 'Reservar dinero'}
          </span>
          <button
            onClick={() => setIsWithdraw((p) => !p)}
            className={`rounded-full px-3 py-1 text-xs font-medium transition-colors ${
              isWithdraw
                ? 'bg-orange-100 text-orange-700'
                : 'bg-[#e8f0f8] text-[#0060ad]'
            }`}
          >
            {isWithdraw ? 'Modo liberar' : 'Modo reservar'}
          </button>
        </div>
        <button
          type="button"
          aria-label="Cerrar panel de reserva"
          onClick={onCancel}
          className="text-[#5d605f] hover:text-[#303333]"
        >
          <X size={16} aria-hidden="true" />
        </button>
      </div>

      <div className="mb-3 flex gap-2">
        {QUICK_AMOUNTS.map((amt) => (
          <button
            key={amt}
            onClick={() => handleQuick(amt)}
            disabled={isLoading}
            className={`flex-1 rounded-lg py-2 text-sm font-semibold transition-colors disabled:opacity-50 ${
              isWithdraw
                ? 'bg-orange-100 text-orange-700 hover:bg-orange-200'
                : 'bg-[#e8f0f8] text-[#0060ad] hover:bg-[#d0e4f5]'
            }`}
          >
            {isWithdraw ? '-' : '+'}{amt}€
          </button>
        ))}
      </div>

      <div className="mb-2 flex gap-2">
        <AmountInput
          type="number"
          min="0"
          step="0.01"
          wrapperClassName="flex-1 text-sm"
          value={customAmount}
          onChange={(e) => setCustomAmount(e.target.value)}
          placeholder="Cantidad personalizada"
          className={`w-full rounded-lg border px-3 py-2 text-sm outline-none focus:ring-2 ${
            isWithdraw
              ? 'border-orange-300 focus:ring-orange-200'
              : 'border-[#e0e7ef] focus:ring-[#3B82F6]/20'
          }`}
        />
        <button
          onClick={handleCustomSubmit}
          disabled={isLoading || !customAmount}
          className="rounded-lg bg-[#0060ad] px-4 py-2 text-sm font-semibold text-white hover:bg-[#0052a3] disabled:opacity-50 transition-colors"
        >
          {isLoading ? '...' : isWithdraw ? 'Liberar' : 'Reservar'}
        </button>
      </div>

      <input
        type="text"
        value={note}
        onChange={(e) => setNote(e.target.value)}
        placeholder="Nota opcional..."
        maxLength={200}
        className={`w-full rounded-lg border border-[#e0e7ef] px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-[#3B82F6]/20 ${coverField(note)}`}
      />
    </fieldset>
  );
}
