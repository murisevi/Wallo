'use client';

import { useEffect, useState, type ReactNode } from 'react';
import { useRouter, usePathname } from 'next/navigation';
import { LogOut, RefreshCw } from 'lucide-react';
import { useAuth } from '@/providers/auth-provider';
import NavLinkWithPrefetch from '@/components/features/NavLinkWithPrefetch';
import { HideAmountsButton } from '@/components/features/amounts';
import { AutomaticBankSync } from '@/components/features/banking/AutomaticBankSync';
import { AutomaticInvestmentSync } from '@/components/features/investments/AutomaticInvestmentSync';
import {
  ActionSlotProvider,
  MobileHeader,
} from '@/components/features/mobile/MobileHeader';
import { MoreSheet } from '@/components/features/mobile/MoreSheet';
import { TabBar } from '@/components/features/mobile/TabBar';
import { LostResult } from '@/components/features/LostResult';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useKeyboardRoom } from '@/hooks/useKeyboardRoom';
import { watchBack } from '@/lib/back-guard';
import { isBankCallback } from '@/lib/banking-state';
import { activeTab, isInSection, pageTitle, TOP_MENU } from '@/lib/navigation';

export default function DashboardLayout({ children }: { children: ReactNode }) {
  const { user, status, logout, retry } = useAuth();
  const router = useRouter();
  const pathname = usePathname();
  const { name } = useAmountText();
  const [isMoreOpen, setIsMoreOpen] = useState(false);
  const [actionSlot, setActionSlot] = useState<HTMLElement | null>(null);

  useKeyboardRoom();
  useEffect(watchBack, []);

  useEffect(() => {
    if (status === 'anonymous') router.replace('/login');
  }, [status, router]);

  if (status === 'checking') {
    return (
      <div className="flex min-h-full items-center justify-center">
        <div className="h-8 w-8 animate-spin rounded-full border-4 border-[#e8f0f8] border-t-[#0060ad]" />
      </div>
    );
  }

  if (status === 'anonymous') return null;

  // The session may be fine, so keep it and let the user try again.
  if (status === 'unreachable') {
    return (
      <div className="flex min-h-full flex-1 items-center justify-center px-4 py-16">
        <div className="w-full max-w-sm rounded-3xl bg-white px-8 py-12 text-center shadow-card-lg">
          <h1 className="text-base font-bold text-[#303333]">No se pudo conectar con Wallo</h1>
          <p className="mt-2 text-sm text-[#5d605f]">
            Tu sesión sigue abierta. Comprueba tu conexión e inténtalo de nuevo.
          </p>
          <button
            onClick={retry}
            className="mt-6 inline-flex items-center gap-2 rounded-full bg-gradient-to-r from-[#0060ad] to-[#68abff] px-5 py-2.5 text-sm font-bold text-white hover:opacity-90 transition-all"
          >
            <RefreshCw size={14} />
            Reintentar
          </button>
        </div>
      </div>
    );
  }

  // While the server confirms the session, the page can already ask for its own data:
  // without a valid token it gets nothing but a 401, which leads to /login.

  const userName = name(user?.name ?? '', '');
  const firstName = name(user?.name.split(' ')[0] ?? '', '');
  const initials = userName
    ? userName
        .split(' ')
        .map((w) => w[0])
        .slice(0, 2)
        .join('')
        .toUpperCase()
    : '';

  const isHome = pathname === '/dashboard';
  const openMore = () => setIsMoreOpen(true);

  return (
    <div className="flex min-h-full flex-col">
      {/* Not when coming back from the bank: a return that is not valid asks it nothing,
          and one that is downloads the data by itself. */}
      {!isBankCallback(pathname) && (
        <>
          <AutomaticBankSync isAnnounced={!isHome} />
          <AutomaticInvestmentSync />
        </>
      )}

      <MobileHeader
        title={isHome ? (user ? (firstName ? `Hola, ${firstName}` : 'Hola') : '') : pageTitle(pathname)}
        isHome={isHome}
        onBack={activeTab(pathname) === 'more' ? openMore : undefined}
        onSlot={setActionSlot}
      />

      <LostResult />

      {/* Top navigation */}
      <header className="sticky top-0 z-20 bg-white/90 backdrop-blur-md shadow-header movil:hidden">
        <div className="mx-auto flex h-14 max-w-7xl items-center justify-between px-4 sm:px-6 lg:px-8">
          {/* Logo + nav links */}
          <div className="flex items-center gap-5 xl:gap-8">
            <span className="text-xl font-extrabold tracking-tight text-[#0060ad]">Wallo</span>
            <nav className="hidden lg:flex items-center gap-1">
              {TOP_MENU.map((section) => {
                const { href, label } = section;
                const isActive = isInSection(section, pathname);
                return (
                  <NavLinkWithPrefetch
                    key={href}
                    href={href}
                    className={`relative px-3 py-4 text-sm font-medium transition-colors ${
                      isActive
                        ? 'text-[#0060ad] after:absolute after:bottom-0 after:left-0 after:right-0 after:h-0.5 after:bg-[#0060ad] after:rounded-t-full'
                        : 'text-[#5d605f] hover:text-[#303333]'
                    }`}
                  >
                    {label}
                  </NavLinkWithPrefetch>
                );
              })}
            </nav>
          </div>

          {/* User info + privacy toggle + logout */}
          <div className="flex items-center gap-3">
            {/* Hidden at lg: the seven links leave no room for it */}
            <span className="hidden max-w-48 truncate text-sm font-medium text-[#303333] sm:block lg:hidden xl:block">
              {userName}
            </span>
            <HideAmountsButton />
            <div className="flex h-8 w-8 items-center justify-center rounded-full bg-[#e8f0f8] text-xs font-bold text-[#0060ad]">
              {initials}
            </div>
            <button
              onClick={logout}
              title="Cerrar sesión"
              className="flex h-8 w-8 items-center justify-center rounded-lg text-[#5d605f] hover:bg-[#f3f4f3] hover:text-[#303333] transition-colors"
            >
              <LogOut size={16} />
            </button>
          </div>
        </div>

        {/* Without room for the links next to the logo */}
        <div className="flex lg:hidden overflow-x-auto gap-1 border-t border-[#f3f4f3] px-4 sm:px-6">
          {TOP_MENU.map((section) => {
            const { href, label } = section;
            const isActive = isInSection(section, pathname);
            return (
              <NavLinkWithPrefetch
                key={href}
                href={href}
                className={`shrink-0 whitespace-nowrap px-3 py-2 text-center text-xs font-medium transition-colors ${
                  isActive ? 'text-[#0060ad] border-b-2 border-[#0060ad]' : 'text-[#5d605f]'
                }`}
              >
                {label}
              </NavLinkWithPrefetch>
            );
          })}
        </div>
      </header>

      {/* Page content */}
      <main className="mx-auto w-full max-w-7xl flex-1 px-4 py-8 sm:px-6 lg:px-8 movil:pt-2 movil:pr-(--gutter-right) movil:pb-[calc(var(--tab-bar)+var(--safe-bottom)+1.5rem)] movil:pl-(--gutter-left)">
        <ActionSlotProvider slot={actionSlot}>{children}</ActionSlotProvider>
      </main>

      <footer className="py-6 text-center text-xs text-[#5d605f] movil:hidden">© 2026 Wallo.</footer>

      <TabBar pathname={pathname} isMoreOpen={isMoreOpen} onMore={openMore} />
      {isMoreOpen && <MoreSheet pathname={pathname} onClose={() => setIsMoreOpen(false)} />}
    </div>
  );
}
