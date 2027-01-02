'use client';

import { useState } from 'react';

/** Whether the values of a form are no longer those that it was opened with. */
export function useHasChanged(...values: Array<string | boolean | null | undefined>): boolean {
  const [initial] = useState(values);
  return values.some((value, index) => value !== initial[index]);
}
