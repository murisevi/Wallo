'use client';

import { useEffect, useRef, useState, type RefObject } from 'react';

/** How far below the screen an element starts to load. */
const MARGIN = '400px 0px';

/** Becomes true, and stays so, when the element is on screen or about to be. */
export function useNearViewport<T extends Element>(): [RefObject<T | null>, boolean] {
  const ref = useRef<T>(null);
  const [near, setNear] = useState(false);

  useEffect(() => {
    if (near || !ref.current) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) setNear(true);
      },
      { rootMargin: MARGIN },
    );
    observer.observe(ref.current);
    return () => observer.disconnect();
  }, [near]);

  return [ref, near];
}
