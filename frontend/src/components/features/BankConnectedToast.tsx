'use client';

import { Suspense, useEffect, useState } from 'react';
import { usePathname, useSearchParams } from 'next/navigation';
import { Toast } from './Toast';

const VISIBLE_MS = 3500;

function ConnectedToast() {
  const connected = useSearchParams().get('connected') === '1';
  const pathname = usePathname();
  // Kept apart from the URL, which loses the parameter as soon as it has been read.
  const [visible, setVisible] = useState(connected);

  useEffect(() => {
    if (!connected) return;
    // A reload must not announce the connection again.
    window.history.replaceState(null, '', pathname);
  }, [connected, pathname]);

  useEffect(() => {
    if (!visible) return;
    const timer = setTimeout(() => setVisible(false), VISIBLE_MS);
    return () => clearTimeout(timer);
  }, [visible]);

  if (!visible) return null;
  return (
    <Toast
      message="¡Banco conectado correctamente!"
      type="success"
      onClose={() => setVisible(false)}
    />
  );
}

/** Confirms the connection when the user comes back from the bank (`?connected=1`). */
export function BankConnectedToast() {
  return (
    <Suspense fallback={null}>
      <ConnectedToast />
    </Suspense>
  );
}
