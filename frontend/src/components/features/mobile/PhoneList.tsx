import type { ReactNode } from 'react';
import Link from 'next/link';

interface PhoneSectionProps {
  title: string;
  /** Where all of it is. */
  href?: string;
  children: ReactNode;
}

/** A part of a page on a phone, with its name above. */
export function PhoneSection({ title, href, children }: PhoneSectionProps) {
  return (
    <section>
      <div className="mb-1 flex min-h-11 items-center justify-between gap-3 pl-1">
        <h2 className="min-w-0 text-[17px] font-bold text-[#303333]">{title}</h2>
        {href && (
          <Link
            href={href}
            className="flex min-h-11 shrink-0 items-center pr-1 pl-3 text-sm font-bold text-[#0060ad]"
          >
            Ver todo<span className="sr-only">: {title}</span>
          </Link>
        )}
      </div>
      {children}
    </section>
  );
}

/** Rows on one card. Each <li> has to be a "group/row", for the lines between them. */
export function PhoneCard({ children }: { children: ReactNode }) {
  return <ul className="overflow-hidden rounded-2xl bg-white shadow-card">{children}</ul>;
}

/** For what can be touched in a row: a link or a button, with a PhoneRow inside. */
export const ROW_TARGET =
  'flex w-full items-center gap-3 pl-3.5 text-left outline-none active:bg-[#f3f4f3] focus-visible:ring-2 focus-visible:ring-[#0060ad]/40 focus-visible:ring-inset';

interface PhoneRowProps {
  /** 40 px wide. */
  icon: ReactNode;
  title: ReactNode;
  detail?: ReactNode;
  /** At the right, usually an amount. */
  value: ReactNode;
  valueClassName?: string;
  /** What goes below the value. */
  note?: ReactNode;
}

/** With the looks of the movements. A long name takes two lines: it says what the row is. */
export function PhoneRow({
  icon,
  title,
  detail,
  value,
  valueClassName = 'text-[#303333]',
  note,
}: PhoneRowProps) {
  return (
    <>
      {icon}
      <span className="flex min-h-[3.875rem] min-w-0 flex-1 items-center gap-3 border-t border-[#f0f1f0] py-2 pr-3.5 group-first/row:border-transparent">
        <span className="min-w-0 flex-1">
          <span className="line-clamp-2 text-[15px] leading-5 font-bold break-words text-[#303333]">
            {title}
          </span>
          {detail && (
            <span className="mt-0.5 block text-[12.5px] leading-[1.125rem] text-[#5d605f]">
              {detail}
            </span>
          )}
        </span>
        <span className="shrink-0 text-right tabular-nums">
          <span className={`block text-[15px] font-bold ${valueClassName}`}>{value}</span>
          {note && <span className="mt-0.5 block text-xs text-[#5d605f]">{note}</span>}
        </span>
      </span>
    </>
  );
}
