'use client';

import { useEffect, useState } from 'react';

/** Render again every minute: "hace 5 min" stops being true by itself. */
export function useMinuteTick() {
  const [, setTick] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => setTick((tick) => tick + 1), 60_000);
    return () => clearInterval(timer);
  }, []);
}
