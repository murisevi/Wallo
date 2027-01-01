'use client';

import { useEffect, type ReactNode } from 'react';
import { ChevronRight, X } from 'lucide-react';
import NavLinkWithPrefetch from '@/components/features/NavLinkWithPrefetch';
import { Amount } from '@/components/features/amounts';
import { CloseButton, ModalDialog } from '@/components/features/ModalDialog';
import { useDashboard } from '@/hooks/useDashboard';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useIsPhone } from '@/hooks/useIsPhone';
import { useModalDialog } from '@/hooks/useModalDialog';
import { formatDate, parseLocalDate } from '@/lib/format';
import { isInSection, MORE } from '@/lib/navigation';

/** The link of the top menu, which takes the place of this one: of the section, if it has one. */
function topMenuLink(pathname: string): HTMLAnchorElement | undefined {
  const links = [...document.querySelectorAll<HTMLAnchorElement>('header a')].filter((link) =>
    link.checkVisibility(),
  );
  return links.find((link) => link.pathname === pathname) ?? links[0];
}

/** What is behind "Más" in the menu of a phone. */
export function MoreSheet({ pathname, onClose }: { pathname: string; onClose: () => void }) {
  const { dialogRef, titleId, close } = useModalDialog();
  const { data } = useDashboard();
  const { name } = useAmountText();
  const next = data?.upcoming_charges[0];
  const isPhone = useIsPhone();

  // On its side, or in a wider window, a tablet has the menu of a computer.
  useEffect(() => {
    if (isPhone) return;
    close();
    topMenuLink(pathname)?.focus();
  }, [isPhone, close, pathname]);

  const details: Record<string, ReactNode> = {
    '/budgets': 'Tu límite en cada categoría',
    '/goals': data ? (
      <>
        <Amount value={data.reserved_for_goals} currency={data.currency} /> reservados
      </>
    ) : (
      'Lo que reservas para tus planes'
    ),
    '/recurring': next
      ? `Próximo: ${name(next.display_name)}, ${formatDate(parseLocalDate(next.next_predicted_date), {
          day: 'numeric',
          month: 'short',
        })}`
      : 'Pagos y cobros que se repiten',
    '/settings': 'Perfil, bancos y sesiones',
  };

  return (
    <ModalDialog
      dialogRef={dialogRef}
      titleId={titleId}
      onClose={onClose}
      className="sheet m-auto w-full max-w-md rounded-2xl bg-[#faf9f8] p-0 shadow-xl [--sheet-color:#faf9f8] backdrop:bg-black/40"
    >
      <div>
        <div className="sheet-head flex items-center justify-between">
          <h2 id={titleId} className="text-lg font-extrabold text-[#303333]">
            Más
          </h2>
          <CloseButton aria-label="Cerrar" className="text-[#5d605f]">
            <X size={22} aria-hidden="true" />
          </CloseButton>
        </div>
        <ul className="divide-y divide-[#f0f1f0] rounded-2xl bg-white shadow-card">
          {MORE.map((section) => {
            const { href, label, icon: Icon } = section;
            return (
              <li key={href}>
                <NavLinkWithPrefetch
                  href={href}
                  isCurrent={isInSection(section, pathname)}
                  onClick={close}
                  className="flex min-h-[3.875rem] items-center gap-3 px-3.5 py-2 active:bg-[#f3f4f3]"
                >
                  <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-[#e8f0f8] text-[#0060ad]">
                    <Icon size={19} aria-hidden="true" />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block text-[15px] font-bold text-[#303333]">{label}</span>
                    <span className="block truncate text-[12.5px] text-[#5d605f]">
                      {details[href]}
                    </span>
                  </span>
                  <ChevronRight size={18} className="shrink-0 text-[#5d605f]" aria-hidden="true" />
                </NavLinkWithPrefetch>
              </li>
            );
          })}
        </ul>
      </div>
    </ModalDialog>
  );
}
