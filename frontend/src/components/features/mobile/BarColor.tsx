'use client';

import { usePathname } from 'next/navigation';
import { PHONE } from '@/hooks/useIsPhone';

/** The colours of --background and of the top of the green header of Inicio. */
const PAGE = '#faf9f8';
const HOME = '#e8f5ee';

/**
 * Colour of the strip with the clock. In the app installed on an iPhone it is outside the
 * page and white, so without this the header of the page would look cut. On a computer some
 * browsers would paint their own bars with it.
 */
export function BarColor() {
  const isHome = usePathname() === '/dashboard';
  return <meta name="theme-color" media={PHONE} content={isHome ? HOME : PAGE} />;
}
