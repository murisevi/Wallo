'use client';

import { BankPicker } from '@/components/features/banking/BankPicker';

export default function ConnectBankPage() {
  return (
    <div className="mx-auto max-w-3xl space-y-8">
      <div>
        <h1 className="text-3xl font-extrabold tracking-tight text-[#303333] movil:sr-only">Conecta tu banco</h1>
        <p className="mt-1 text-sm text-[#5d605f]">
          Selecciona el país y tu entidad bancaria para continuar
        </p>
      </div>

      <BankPicker variant="grid" />
    </div>
  );
}
