// Settings-specific TypeScript interfaces matching backend schemas.

export interface UserProfile {
  id: string;
  email: string;
  full_name: string;
  currency: 'EUR' | 'USD' | 'GBP';
  timezone: string;
  created_at: string;
}

export interface UserProfileUpdate {
  full_name?: string;
  email?: string;
  currency?: 'EUR' | 'USD' | 'GBP';
}

export interface BankConnection {
  id: string;
  bank_name: string;
  bank_country: string;
  bank_logo: string | null;
  /**
   * 'expired': the bank needs the user's consent again. 'disconnected': only its history
   * is left, and only the lists that ask for it include it.
   */
  status: 'active' | 'expired' | 'disconnected';
  accounts_count: number;
  /** The newest balance. The movements may be older: to date the data, `last_success_at`. */
  last_synced_at: string | null;
  /** When everything was last downloaded, or null if it never was. */
  last_success_at: string | null;
  /** Whether the server is downloading data of the user, from this tab or not. */
  is_syncing: boolean;
  /** When the user's consent ends. */
  session_valid_until: string | null;
  /** Why the last sync could not bring everything, or null if it did. */
  sync_error: 'session_expired' | 'rate_limited' | 'failed' | null;
  created_at: string;
}

export type ExternalClosureStatus =
  | 'closed'
  | 'pending'
  | 'failed'
  | 'expired'
  | 'skipped_shared'
  | 'not_applicable';

export interface DisconnectBankResponse {
  connection_id: string;
  local_disconnected: boolean;
  external_closure_status: ExternalClosureStatus;
  history_preserved: boolean;
  history_deletion_available: boolean;
  bank_consent_notice: string;
}

export interface BankSessionClosure {
  id: string;
  connection_id: string | null;
  status: 'pending' | 'closed' | 'failed' | 'expired';
  attempts: number;
  max_attempts: number;
  next_retry_at: string | null;
  expires_at: string;
  last_error_code: string | null;
  created_at: string;
  updated_at: string;
}

export interface UserSessionInfo {
  id: string;
  label: string | null;
  created_at: string;
  expires_at: string;
  is_current: boolean;
}
