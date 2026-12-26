'use client';

import { useQuery } from '@tanstack/react-query';
import { queries } from '@/lib/queries';

/** All system + user-custom categories. */
export function useCategories() {
  return useQuery(queries.categories());
}
