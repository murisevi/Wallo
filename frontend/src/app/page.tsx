'use client';

import { useEffect } from 'react';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/providers/auth-provider';

export default function Home() {
  const { status } = useAuth();
  const router = useRouter();

  useEffect(() => {
    if (status === 'checking') return;
    router.replace(status === 'anonymous' ? '/login' : '/dashboard');
  }, [status, router]);

  return (
    <div className="flex min-h-full flex-1 items-center justify-center">
      <div className="h-8 w-8 animate-spin rounded-full border-4 border-amber-200 border-t-amber-600" />
    </div>
  );
}
