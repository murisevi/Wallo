'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '@/lib/api';
import { invalidateAfter } from '@/lib/invalidation';
import { queries } from '@/lib/queries';
import { useAuth } from '@/providers/auth-provider';
import type { UserProfile, UserProfileUpdate } from '@/types/settings';

export function useProfile() {
  return useQuery(queries.profile());
}

export function useUpdateProfile() {
  const queryClient = useQueryClient();
  const { updateUser } = useAuth();
  return useMutation({
    mutationFn: (data: UserProfileUpdate) => api.patch<UserProfile>('/auth/profile', data),
    onSuccess: (profile) => {
      queryClient.setQueryData(queries.profile().queryKey, profile);
      // The header and the dashboard take the name and currency from the session.
      updateUser({
        name: profile.full_name,
        email: profile.email,
        currency: profile.currency,
      });
      void invalidateAfter(queryClient, 'profile');
    },
  });
}
