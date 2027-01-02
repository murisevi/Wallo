'use client';

import Link from 'next/link';
import { useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef, type PointerEvent, type ReactNode } from 'react';
import { prefetchSection } from '@/lib/prefetch';

/** Shorter hovers are the pointer passing over the menu, not an intention to click. */
const HOVER_INTENT_MS = 60;

interface NavLinkWithPrefetchProps {
  href: string;
  className?: string;
  /** It is the section that is open. */
  isCurrent?: boolean;
  onClick?: () => void;
  children: ReactNode;
}

export default function NavLinkWithPrefetch({
  href,
  className,
  isCurrent,
  onClick,
  children,
}: NavLinkWithPrefetchProps) {
  const queryClient = useQueryClient();
  const hoverTimer = useRef<number | undefined>(undefined);

  const prefetch = () => prefetchSection(queryClient, href);
  const cancelHover = () => window.clearTimeout(hoverTimer.current);

  useEffect(() => cancelHover, []);

  function handlePointerEnter(event: PointerEvent) {
    if (event.pointerType !== 'mouse') return;
    hoverTimer.current = window.setTimeout(prefetch, HOVER_INTENT_MS);
  }

  return (
    <Link
      href={href}
      className={className}
      aria-current={isCurrent ? 'page' : undefined}
      onClick={onClick}
      onPointerEnter={handlePointerEnter}
      onPointerLeave={cancelHover}
      onPointerDown={prefetch}
      onFocus={prefetch}
    >
      {children}
    </Link>
  );
}
