import type { Metadata, Viewport } from 'next';
import { Manrope } from 'next/font/google';
import { QueryProvider } from '@/providers/query-provider';
import { AuthProvider } from '@/providers/auth-provider';
import { BarColor } from '@/components/features/mobile/BarColor';
import './globals.css';

const manrope = Manrope({
  subsets: ['latin'],
  variable: '--font-manrope',
  display: 'swap',
});

export const metadata: Metadata = {
  title: 'Wallo — Finanzas Personales',
  description: 'Gestiona tus finanzas personales con Open Banking',
  // On the home screen of an iPhone: a short name, and the clock above the page.
  appleWebApp: { title: 'Wallo', statusBarStyle: 'default' },
};

// The page reaches the edges of the screen: --safe-* in globals.css says what they cover.
export const viewport: Viewport = { viewportFit: 'cover' };

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="es" className={`${manrope.variable} h-full antialiased`}>
      <body className="min-h-full flex flex-col bg-[#faf9f8] text-[#303333] font-[family-name:var(--font-manrope)]">
        <BarColor />
        <QueryProvider>
          <AuthProvider>{children}</AuthProvider>
        </QueryProvider>
      </body>
    </html>
  );
}
