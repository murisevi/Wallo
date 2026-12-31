import { RefreshCw } from 'lucide-react';

export function LoadError({ onRetry }: { onRetry: () => void }) {
  return (
    <div className="rounded-2xl bg-white px-6 py-8 text-center shadow-card-md">
      <p className="text-sm font-medium text-red-600">No se pudieron cargar las transacciones.</p>
      <button
        onClick={onRetry}
        className="mt-3 inline-flex items-center gap-2 rounded-full bg-gradient-to-r from-[#0060ad] to-[#68abff] px-5 py-2.5 text-sm font-bold text-white hover:opacity-90 transition-all"
      >
        <RefreshCw size={13} />
        Reintentar
      </button>
    </div>
  );
}
