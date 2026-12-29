import Link from 'next/link';
import { ArrowLeftRight } from 'lucide-react';
import type { TransfersLeftOut } from '@/types/reports';
import { Amount } from '@/components/features/amounts';

interface TransfersNoticeProps {
  transfers: TransfersLeftOut;
  /** The list of those transfers. */
  href: string;
}

/** How much the expenses and the income leave out, to notice if it is too much. */
export function TransfersNotice({ transfers, href }: TransfersNoticeProps) {
  if (transfers.count === 0) return null;
  const hasAmount = Number(transfers.amount) > 0;
  return (
    <p className="flex items-start gap-2 px-1 text-sm text-gray-500">
      <ArrowLeftRight size={14} className="mt-[3px] shrink-0" />
      <span>
        No incluye traspasos entre tus cuentas: {transfers.count}
        {hasAmount && (
          <>
            , por <Amount value={transfers.amount} currency="EUR" />
          </>
        )}
        .{' '}
        <Link href={href} className="font-semibold text-[#0060ad] hover:underline">
          Ver traspasos
        </Link>
      </span>
    </p>
  );
}
