import { Ellipsis } from 'lucide-react';
import NavLinkWithPrefetch from '@/components/features/NavLinkWithPrefetch';
import { activeTab, TABS } from '@/lib/navigation';

/** On its side a phone has little height, so the icon goes next to its name. */
const tabClass = (isActive: boolean) =>
  `flex h-(--tab-bar) touch-manipulation flex-col items-center justify-center gap-[3px] rounded-xl pt-1 text-[10.5px] max-[359px]:text-[9.5px] short:flex-row short:pt-0 short:gap-1.5 short:text-xs ${
    isActive ? 'font-extrabold text-[#0060ad]' : 'font-semibold text-[#5d605f]'
  }`;

interface TabBarProps {
  pathname: string;
  isMoreOpen: boolean;
  onMore: () => void;
}

/**
 * The menu of a phone, at the bottom. Its shadow is more white below the screen: when iOS
 * raises the menu, the page is not seen passing under it.
 */
export function TabBar({ pathname, isMoreOpen, onMore }: TabBarProps) {
  const active = activeTab(pathname);
  return (
    <nav
      aria-label="Secciones"
      className="fixed inset-x-0 bottom-0 z-30 hidden grid-cols-5 translate-y-(--lift-bottom) bg-white pr-[max(0.375rem,var(--safe-right))] pb-(--safe-bottom) pl-[max(0.375rem,var(--safe-left))] shadow-[0_-1px_0_#30333314,0_2.5rem_0_#ffffff,0_5rem_0_#ffffff] movil:grid"
    >
      {TABS.map(({ href, label, icon: Icon }) => (
        <NavLinkWithPrefetch
          key={href}
          href={href}
          isCurrent={active === href}
          className={tabClass(active === href)}
        >
          <Icon size={22} strokeWidth={active === href ? 2.4 : 2} aria-hidden="true" />
          {label}
        </NavLinkWithPrefetch>
      ))}
      <button
        type="button"
        onClick={onMore}
        aria-haspopup="dialog"
        aria-expanded={isMoreOpen}
        aria-current={active === 'more' ? 'page' : undefined}
        className={tabClass(active === 'more')}
      >
        <Ellipsis size={22} strokeWidth={active === 'more' ? 2.4 : 2} aria-hidden="true" />
        Más
      </button>
    </nav>
  );
}
