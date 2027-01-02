import {
  ArrowLeftRight,
  ChartPie,
  House,
  Repeat,
  Settings,
  Target,
  TrendingUp,
  Wallet,
  type LucideIcon,
} from 'lucide-react';

export interface Section {
  href: string;
  label: string;
  icon: LucideIcon;
}

const home: Section = { href: '/dashboard', label: 'Inicio', icon: House };
const movements: Section = { href: '/transactions', label: 'Movimientos', icon: ArrowLeftRight };
const budgets: Section = { href: '/budgets', label: 'Presupuestos', icon: Wallet };
const goals: Section = { href: '/goals', label: 'Objetivos', icon: Target };
const investments: Section = { href: '/investments', label: 'Inversiones', icon: TrendingUp };
const reports: Section = { href: '/reports', label: 'Informes', icon: ChartPie };
const recurring: Section = { href: '/recurring', label: 'Recurrentes', icon: Repeat };
const settings: Section = { href: '/settings', label: 'Ajustes', icon: Settings };

/** The menu of a computer. Recurrentes opens from Inicio and Movimientos. */
export const TOP_MENU = [home, movements, budgets, goals, investments, reports, settings];

/** The menu at the bottom of a phone, which ends with "Más", and what "Más" opens. */
export const TABS = [home, movements, reports, investments];
export const MORE = [budgets, goals, recurring, settings];

export function isInSection({ href }: Section, pathname: string): boolean {
  return pathname === href || pathname.startsWith(`${href}/`);
}

/** The tab to mark: its href, 'more' for what is in "Más", or null outside every section. */
export function activeTab(pathname: string): string | null {
  const isHere = (section: Section) => isInSection(section, pathname);
  return TABS.find(isHere)?.href ?? (MORE.some(isHere) ? 'more' : null);
}

/** The name of the page in the header of a phone. */
export function pageTitle(pathname: string): string {
  const section = [...TABS, ...MORE].find((one) => isInSection(one, pathname));
  return section?.label ?? 'Conectar banco';
}
