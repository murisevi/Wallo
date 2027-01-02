'use client';

import { useState } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import {
  Check,
  ChevronDown,
  Download,
  Loader2,
  LogOut,
  Plus,
  ShieldCheck,
  Trash2,
  X,
} from 'lucide-react';
import { useAuth } from '@/providers/auth-provider';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useModalDialog } from '@/hooks/useModalDialog';
import { useProfile, useUpdateProfile } from '@/hooks/useProfile';
import { useAllConnections, useDisconnectBank, useRenewConsent } from '@/hooks/useConnections';
import { BankConnectedToast } from '@/components/features/BankConnectedToast';
import { BankClosures } from '@/components/features/banking/BankClosures';
import { BankPicker } from '@/components/features/banking/BankPicker';
import { DisconnectedBanks } from '@/components/features/banking/DisconnectedBanks';
import { CloseButton, DialogFields, ModalDialog } from '@/components/features/ModalDialog';
import { Toast, type ToastProps } from '@/components/features/Toast';
import { authApi, bankingApi } from '@/lib/api';
import { normalizeBankSearch } from '@/lib/countries';
import { formatDate, relativeTime } from '@/lib/format';
import {
  MAX_PASSWORD_BYTES,
  MIN_PASSWORD_CHARS,
  measurePassword,
  passwordProblem,
} from '@/lib/password';
import { queries } from '@/lib/queries';
import type { BankConnection } from '@/types/settings';

// ─── Helpers ────────────────────────────────────────────────────────────────

function isSynced(iso: string | null): boolean {
  if (!iso) return false;
  return Date.now() - new Date(iso).getTime() < 3_600_000; // < 1h
}

// ─── Section card ────────────────────────────────────────────────────────────

function SectionCard({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="rounded-2xl bg-white p-6 shadow-card">
      <h2 className="mb-5 text-base font-bold text-[#1a1a1a]">{title}</h2>
      {children}
    </div>
  );
}

// ─── Add Bank Modal ──────────────────────────────────────────────────────────

const MODAL =
  'sheet m-auto max-h-[calc(100dvh-2rem)] w-[calc(100vw-2rem)] max-w-md overflow-y-auto rounded-2xl bg-white p-0 shadow-2xl backdrop:bg-black/40';

function AddBankModal({ onClose }: { onClose: () => void }) {
  const { dialogRef, titleId } = useModalDialog();
  return (
    <ModalDialog
      dialogRef={dialogRef}
      titleId={titleId}
      onClose={onClose}
      className={MODAL}
    >
      <div>
        <div className="sheet-head flex items-center justify-between border-b border-gray-100 px-6 py-4">
          <h3 id={titleId} className="text-base font-bold text-[#1a1a1a]">Añadir banco</h3>
          <CloseButton aria-label="Cerrar" className="text-gray-400 hover:text-gray-600">
            <X size={18} />
          </CloseButton>
        </div>

        <div className="sheet-body px-6 py-4">
          <DialogFields>
            <BankPicker variant="list" returnTo="/settings" />
          </DialogFields>
        </div>
      </div>
    </ModalDialog>
  );
}

// ─── Disconnect Confirm Modal (T3.5) ─────────────────────────────────────────

function DisconnectModal({
  connection,
  onConfirm,
  onDownloadCsv,
  onCancel,
  isPending,
  isExporting,
  error,
}: {
  connection: BankConnection;
  onConfirm: () => void;
  onDownloadCsv: () => void;
  onCancel: () => void;
  isPending: boolean;
  isExporting: boolean;
  error: string | null;
}) {
  const { problem } = useAmountText();
  const { dialogRef, titleId } = useModalDialog();
  return (
    <ModalDialog
      dialogRef={dialogRef}
      titleId={titleId}
      onClose={onCancel}
      busy={
        (isPending && `Desvinculando ${connection.bank_name}…`) ||
        (isExporting && 'Descargando el historial…')
      }
      className={MODAL}
    >
      <div className="p-6">
        <h3 id={titleId} className="sheet-head text-base font-bold text-[#1a1a1a]">
          Desvincular {connection.bank_name}
        </h3>
        <div className="sheet-body">
          <p className="mt-1.5 text-xs text-gray-500">
          Esta acción separa tres efectos para que sepas exactamente qué cambia:
        </p>

        <ul className="mt-4 space-y-2.5 text-xs leading-relaxed text-[#303333]">
          <li className="rounded-xl bg-[#FAFAFA] p-3">
            <span className="font-semibold">1. Desconexión local:</span> se detienen nuevas
            descargas, se descartan respuestas tardías y las cuentas y cargos exclusivos de este
            banco dejan de mostrarse en tus vistas activas. Tus demás bancos no cambian.
          </li>
          <li className="rounded-xl bg-[#FAFAFA] p-3">
            <span className="font-semibold">2. Cierre de sesión externo:</span> Wallo solicitará
            a Enable Banking el cierre de la sesión (con reintentos en segundo plano si falla).
            Esto <strong>no revoca automáticamente el consentimiento PSD2 en tu banco</strong>;
            comprueba o retira el permiso en la banca online o app de tu entidad.
          </li>
          <li className="rounded-xl bg-[#FAFAFA] p-3">
            <span className="font-semibold">3. Historial conservado:</span> tus movimientos
            históricos se conservan fuera de las vistas activas para poder descargarlos en CSV o
            reactivarlos si reconectas el banco. El borrado permanente del historial todavía no
            está disponible.
          </li>
        </ul>

        <button
          type="button"
          onClick={onDownloadCsv}
          disabled={isExporting || isPending}
          className="mt-3 flex w-full items-center justify-center gap-2 rounded-xl border border-gray-200 py-2 text-xs font-semibold text-[#0060ad] hover:bg-gray-50 disabled:opacity-60 transition-colors"
        >
          {isExporting ? <Loader2 size={13} className="animate-spin" /> : <Download size={13} />}
          Descargar copia privada del historial (CSV)
        </button>

          {error && (
            <p role="alert" className="mt-3 text-xs font-medium text-red-600">
              {problem(error)}
            </p>
          )}
        </div>

        <div className="sheet-actions mt-4 flex gap-3">
          <CloseButton className="flex-1 rounded-xl border border-gray-200 py-2.5 text-sm font-medium text-gray-600 hover:bg-gray-50 transition-colors">
            Cancelar
          </CloseButton>
          <button
            type="button"
            onClick={onConfirm}
            disabled={isPending || isExporting}
            className="flex-1 rounded-xl bg-red-600 py-2.5 text-sm font-medium text-white hover:bg-red-700 disabled:opacity-60 transition-colors"
          >
            {isPending ? 'Desvinculando…' : 'Desvincular'}
          </button>
        </div>
      </div>
    </ModalDialog>
  );
}

// ─── Skeleton ────────────────────────────────────────────────────────────────

function SkeletonSection({ className = '' }: { className?: string }) {
  return (
    <div className={`rounded-2xl bg-white p-6 shadow-card ${className}`}>
      <div className="mb-5 h-4 w-36 animate-pulse rounded-full bg-gray-100" />
      <div className="space-y-3">
        <div className="h-10 w-full animate-pulse rounded-xl bg-gray-100" />
        <div className="h-10 w-full animate-pulse rounded-xl bg-gray-100" />
      </div>
    </div>
  );
}

// ─── Main Page ───────────────────────────────────────────────────────────────

export default function SettingsPage() {
  const { logout, leave, changePassword } = useAuth();

  // Profile
  const { data: profile, isLoading: profileLoading } = useProfile();
  const updateProfile = useUpdateProfile();
  // Mutations, so that how they end is also told to who has left this page (LostResult).
  const passwordChange = useMutation({
    mutationFn: ({ current, next }: { current: string; next: string }) =>
      changePassword(current, next),
    gcTime: 0, // Not to keep a password in memory.
  });
  const sessionEnd = useMutation({ mutationFn: authApi.revokeSession });
  const allSessionsEnd = useMutation({ mutationFn: authApi.revokeAllSessions });
  const { coverField } = useAmountText();

  const [draftFullName, setDraftFullName] = useState<string | null>(null);
  const [draftCurrency, setDraftCurrency] = useState<'EUR' | 'USD' | 'GBP' | null>(null);

  const fullName = draftFullName ?? profile?.full_name ?? '';
  const email = profile?.email ?? '';
  const currency = draftCurrency ?? profile?.currency ?? 'EUR';

  // Connections, also the disconnected ones that keep their history (T3.5)
  const {
    data: allConnections,
    isLoading: connectionsLoading,
    isError: connectionsFailed,
    refetch: refetchConnections,
  } = useAllConnections();
  const connections = allConnections?.filter((bank) => bank.status !== 'disconnected');
  const disconnected = allConnections?.filter((bank) => bank.status === 'disconnected') ?? [];
  const disconnectBank = useDisconnectBank();
  const renewConsent = useRenewConsent('/settings');

  // Sessions & password rotation (T3.6)
  const {
    data: activeSessions,
    isLoading: sessionsLoading,
    isError: sessionsFailed,
    refetch: refetchSessions,
  } = useQuery(queries.sessions());
  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [changingPassword, setChangingPassword] = useState(false);
  const [revokingId, setRevokingId] = useState<string | null>(null);
  const [revokingAll, setRevokingAll] = useState(false);

  // UI state
  const [showAddBank, setShowAddBank] = useState(false);
  const [disconnectTarget, setDisconnectTarget] = useState<BankConnection | null>(null);
  const [exportingId, setExportingId] = useState<string | null>(null);
  const [lastDisconnectNotice, setLastDisconnectNotice] = useState<string | null>(null);
  const [toast, setToast] = useState<Pick<ToastProps, 'message' | 'type' | 'reason'> | null>(null);
  const [saving, setSaving] = useState(false);

  const newPwSize = measurePassword(newPassword);
  const newPwProblem = passwordProblem(newPassword);

  function showToast(message: string, type: 'success' | 'error', reason?: string) {
    setToast({ message, type, reason });
    setTimeout(() => setToast(null), 4000);
  }

  async function handleSaveProfile() {
    setSaving(true);
    try {
      await updateProfile.mutateAsync({
        full_name: fullName,
        currency,
      });
      showToast('Perfil actualizado correctamente', 'success');
    } catch (err) {
      showToast(err instanceof Error ? err.message : 'Error al guardar el perfil', 'error');
    } finally {
      setSaving(false);
    }
  }

  function handleRenew(connection: BankConnection) {
    renewConsent.mutate(connection, {
      onError: (err) => showToast('No se pudo abrir la página del banco.', 'error', err.message),
    });
  }

  async function handleDownloadConnectionCsv(connection: BankConnection) {
    setExportingId(connection.id);
    try {
      const blob = await bankingApi.exportConnectionCsv(connection.id);
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      const bank = normalizeBankSearch(connection.bank_name).replace(/[^a-z0-9]+/g, '-');
      link.download = `wallo-${bank}.csv`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
      showToast('Historial descargado en CSV', 'success');
    } catch (err) {
      showToast(
        err instanceof Error ? err.message : 'No se pudo descargar el historial CSV',
        'error',
      );
    } finally {
      setExportingId(null);
    }
  }

  async function handleDisconnect() {
    if (!disconnectTarget) return;
    const { id } = disconnectTarget;
    try {
      const result = await disconnectBank.mutateAsync(id);
      // Only its own window: by now there may be another one.
      setDisconnectTarget((current) => (current?.id === id ? null : current));
      setLastDisconnectNotice(result.bank_consent_notice);
      const suffix =
        result.external_closure_status === 'pending'
          ? ' (cierre externo en cola)'
          : result.external_closure_status === 'closed'
            ? ' (sesión cerrada en proveedor)'
            : '';
      showToast(`Banco desvinculado localmente${suffix}`, 'success');
    } catch {
      // The window stays, and says it: a notice of the page would be under it.
    }
  }

  async function handleChangePassword(e: React.FormEvent) {
    e.preventDefault();
    if (!currentPassword || newPwProblem) return;
    setChangingPassword(true);
    try {
      await passwordChange.mutateAsync({ current: currentPassword, next: newPassword });
      setCurrentPassword('');
      setNewPassword('');
      showToast('Contraseña actualizada. Las demás sesiones han sido cerradas.', 'success');
    } catch (err) {
      // Keep user input on recoverable errors so they can fix without retyping.
      showToast(
        err instanceof Error ? err.message : 'No se pudo actualizar la contraseña.',
        'error',
      );
    } finally {
      setChangingPassword(false);
    }
  }

  async function handleRevokeSession(sessionId: string, isCurrent: boolean) {
    setRevokingId(sessionId);
    try {
      await sessionEnd.mutateAsync(sessionId);
      if (isCurrent) {
        leave();
        return;
      }
      await refetchSessions();
      showToast('Sesión revocada correctamente', 'success');
    } catch (err) {
      showToast(err instanceof Error ? err.message : 'No se pudo revocar la sesión', 'error');
    } finally {
      setRevokingId(null);
    }
  }

  async function handleRevokeAllSessions() {
    setRevokingAll(true);
    try {
      await allSessionsEnd.mutateAsync();
      leave();
    } catch (err) {
      showToast(
        err instanceof Error ? err.message : 'No se pudieron cerrar todas las sesiones',
        'error',
      );
      setRevokingAll(false);
    }
  }

  return (
    <div className="mx-auto max-w-2xl space-y-5">
      <div className="movil:sr-only">
        <h1 className="text-2xl font-extrabold tracking-tight text-[#303333]">Ajustes</h1>
        <p className="mt-1 text-sm text-[#5d605f]">
          Gestiona tu perfil, tus bancos conectados y tus sesiones activas.
        </p>
      </div>

      {/* ── 1. Perfil Personal ─────────────────────────────────────────────── */}
      {profileLoading ? (
        <SkeletonSection className="min-h-[366px] sm:min-h-[288px]" />
      ) : (
        <SectionCard title="Perfil Personal">
          <div className="space-y-4">
            <div className="grid gap-4 sm:grid-cols-2">
              <div>
                <label className="mb-1.5 block text-xs font-semibold text-gray-500 uppercase tracking-wide">
                  Nombre completo
                </label>
                <input
                  type="text"
                  value={fullName}
                  onChange={(e) => setDraftFullName(e.target.value)}
                  className={`w-full rounded-xl bg-[#F5F5F5] px-4 py-2.5 text-sm text-[#1a1a1a] outline-none focus:ring-2 focus:ring-[#0060ad]/20 transition-all ${coverField(fullName)}`}
                  placeholder="Tu nombre"
                />
              </div>
              <div>
                <label className="mb-1.5 block text-xs font-semibold text-gray-500 uppercase tracking-wide">
                  Correo electrónico
                </label>
                <input
                  type="email"
                  value={email}
                  readOnly
                  aria-readonly="true"
                  className="w-full cursor-not-allowed rounded-xl bg-[#F5F5F5]/70 px-4 py-2.5 text-sm text-gray-500 outline-none"
                />
                <p className="mt-1 text-[11px] text-gray-400">
                  Es el que usas para entrar. Wallo no ha verificado que te pertenezca, y para
                  cambiarlo hace falta un canal de verificación configurado.
                </p>
              </div>
            </div>

            <div>
              <label className="mb-1.5 block text-xs font-semibold text-gray-500 uppercase tracking-wide">
                Moneda principal
              </label>
              <div className="relative">
                <select
                  value={currency}
                  onChange={(e) => setDraftCurrency(e.target.value as 'EUR' | 'USD' | 'GBP')}
                  className="w-full appearance-none rounded-xl bg-[#F5F5F5] px-4 py-2.5 text-sm text-[#1a1a1a] outline-none focus:ring-2 focus:ring-[#0060ad]/20 transition-all"
                >
                  <option value="EUR">EUR — Euro</option>
                  <option value="USD">USD — Dólar estadounidense</option>
                  <option value="GBP">GBP — Libra esterlina</option>
                </select>
                <ChevronDown
                  size={14}
                  className="pointer-events-none absolute right-4 top-1/2 -translate-y-1/2 text-gray-400"
                />
              </div>
            </div>

            <div className="flex justify-end">
              <button
                onClick={handleSaveProfile}
                disabled={saving}
                className="flex items-center gap-2 rounded-xl bg-gradient-to-r from-[#0060ad] to-[#68abff] px-5 py-2.5 text-sm font-semibold text-white hover:opacity-90 disabled:opacity-60 transition-all"
              >
                {saving ? <Loader2 size={14} className="animate-spin" /> : <Check size={14} />}
                Guardar cambios
              </button>
            </div>
          </div>
        </SectionCard>
      )}

      {/* ── 2. Cuentas Conectadas ───────────────────────────────────────────── */}
      {connectionsLoading ? (
        <SkeletonSection />
      ) : (
        <SectionCard title="Cuentas Conectadas">
          <div className="space-y-3">
            <p className="text-xs leading-relaxed text-gray-500">
              Al recargar Wallo pides a tus bancos los datos más recientes, si hace más de 15
              minutos de los últimos. Al abrirlo se actualiza solo, hasta 4 veces al día.
            </p>

            {lastDisconnectNotice && (
              <div className="flex items-start justify-between gap-3 rounded-xl bg-amber-50 px-4 py-3 text-xs leading-relaxed text-amber-900">
                <p>{lastDisconnectNotice}</p>
                <button
                  type="button"
                  onClick={() => setLastDisconnectNotice(null)}
                  className="shrink-0 text-amber-700 hover:text-amber-900"
                  aria-label="Cerrar aviso"
                >
                  <X size={14} />
                </button>
              </div>
            )}

            <BankClosures connections={allConnections ?? []} />

            {!connections && connectionsFailed ? (
              <div className="py-4 text-center">
                <p className="text-sm font-medium text-red-600">
                  No se pudieron cargar tus bancos.
                </p>
                <button
                  onClick={() => refetchConnections()}
                  className="mt-2 text-sm font-semibold text-[#0060ad] hover:underline"
                >
                  Reintentar
                </button>
              </div>
            ) : (connections ?? []).length === 0 ? (
              <p className="py-4 text-center text-sm text-gray-400">
                No tienes bancos conectados todavía.
              </p>
            ) : (
              (connections ?? []).map((conn) => {
                const expired = conn.status === 'expired';
                const synced = !expired && !conn.sync_error && isSynced(conn.last_success_at);
                const initial = conn.bank_name.charAt(0).toUpperCase();
                return (
                  <div
                    key={conn.id}
                    className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-xl border border-gray-100 bg-[#FAFAFA] px-4 py-3"
                  >
                    {/* Bank icon */}
                    <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-[#0060ad]/10 text-base font-bold text-[#0060ad]">
                      {initial}
                    </div>

                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-2 min-w-0">
                        <p className="truncate text-sm font-semibold text-[#1a1a1a]">
                          {conn.bank_name}
                        </p>
                        {conn.bank_country && (
                          <span className="shrink-0 rounded-full bg-gray-100 px-2 py-0.5 text-[10px] font-semibold uppercase text-gray-500">
                            {conn.bank_country}
                          </span>
                        )}
                      </div>
                      <p className="text-xs text-gray-400">
                        {conn.accounts_count} cuenta{conn.accounts_count !== 1 ? 's' : ''}
                        {!expired &&
                          conn.session_valid_until &&
                          ` · Permiso hasta el ${formatDate(new Date(conn.session_valid_until), {
                            day: 'numeric',
                            month: 'short',
                            year: 'numeric',
                          })}`}
                      </p>
                    </div>

                    {/* On mobile, a second line: the name needs the first one */}
                    <div className="flex w-full flex-wrap items-center justify-between gap-x-4 gap-y-2 pl-14 max-[359px]:pl-0 sm:w-auto sm:pl-0">
                      {/* Status badge */}
                      <span
                        className={`shrink-0 rounded-full px-2.5 py-1 text-xs font-semibold ${
                          expired
                            ? 'bg-red-50 text-red-700'
                            : synced
                              ? 'bg-green-50 text-green-700'
                              : 'bg-gray-100 text-gray-500'
                        }`}
                      >
                        {expired
                          ? 'Permiso caducado'
                          : synced
                            ? 'Sincronizado'
                            : `Última vez: ${relativeTime(conn.last_success_at)}`}
                      </span>

                      <div className="flex shrink-0 gap-3">
                        <button
                          type="button"
                          onClick={() => handleDownloadConnectionCsv(conn)}
                          disabled={exportingId === conn.id}
                          className="text-xs font-semibold text-gray-600 hover:underline disabled:opacity-50"
                        >
                          CSV
                        </button>
                        <button
                          type="button"
                          onClick={() => handleRenew(conn)}
                          disabled={renewConsent.isPending}
                          className="text-xs font-semibold text-[#0060ad] hover:underline disabled:opacity-50"
                        >
                          Renovar
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            disconnectBank.reset();
                            setDisconnectTarget(conn);
                          }}
                          className="text-xs font-semibold text-red-600 hover:underline"
                        >
                          Desvincular
                        </button>
                      </div>
                    </div>
                  </div>
                );
              })
            )}

            <button
              onClick={() => setShowAddBank(true)}
              className="flex w-full items-center justify-center gap-2 rounded-xl border border-dashed border-[#0060ad]/30 py-3 text-sm font-semibold text-[#0060ad] hover:bg-[#0060ad]/5 transition-colors"
            >
              <Plus size={15} />
              Añadir banco
            </button>

            <DisconnectedBanks
              connections={disconnected}
              exportingId={exportingId}
              onDownload={handleDownloadConnectionCsv}
            />
          </div>
        </SectionCard>
      )}

      {/* ── 3. Seguridad y sesiones (T3.6) ─────────────────────────────────── */}
      <SectionCard title="Seguridad y sesiones">
        <div className="space-y-6">
          {/* Password rotation */}
          <form onSubmit={handleChangePassword} className="space-y-3">
            <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-gray-500">
              <ShieldCheck size={14} className="text-[#0060ad]" />
              <span>Cambiar contraseña</span>
            </div>
            <fieldset disabled={changingPassword} className="grid min-w-0 gap-3 sm:grid-cols-2">
              <input
                type="password"
                autoComplete="current-password"
                placeholder="Contraseña actual"
                value={currentPassword}
                onChange={(e) => setCurrentPassword(e.target.value)}
                className="w-full rounded-xl bg-[#F5F5F5] px-4 py-2.5 text-sm text-[#1a1a1a] outline-none focus:ring-2 focus:ring-[#0060ad]/20"
              />
              <input
                type="password"
                autoComplete="new-password"
                placeholder={`Nueva contraseña (mín. ${MIN_PASSWORD_CHARS} caracteres)`}
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
                className="w-full rounded-xl bg-[#F5F5F5] px-4 py-2.5 text-sm text-[#1a1a1a] outline-none focus:ring-2 focus:ring-[#0060ad]/20"
              />
            </fieldset>
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-gray-500">
              <span>
                {newPwSize.chars}/{MIN_PASSWORD_CHARS} caracteres · {newPwSize.bytes}/
                {MAX_PASSWORD_BYTES} bytes UTF-8
                {newPwSize.bytes > MAX_PASSWORD_BYTES && ' (excede el límite)'}
              </span>
              <button
                type="submit"
                disabled={changingPassword || !currentPassword || newPwProblem !== null}
                className="rounded-xl bg-[#0060ad] px-4 py-2 text-xs font-semibold text-white hover:opacity-90 disabled:opacity-50 transition-all"
              >
                {changingPassword ? 'Actualizando…' : 'Actualizar contraseña'}
              </button>
            </div>
          </form>

          {/* Active sessions */}
          <div className="border-t border-gray-100 pt-5">
            <div className="mb-3 flex items-center justify-between gap-2">
              <h3 className="text-xs font-semibold uppercase tracking-wide text-gray-500">
                Sesiones activas
              </h3>
              <button
                type="button"
                onClick={handleRevokeAllSessions}
                disabled={revokingAll}
                className="inline-flex items-center gap-1.5 text-xs font-semibold text-red-600 hover:underline disabled:opacity-50"
              >
                <LogOut size={13} />
                {revokingAll ? 'Cerrando…' : 'Cerrar todas las sesiones'}
              </button>
            </div>

            {sessionsLoading ? (
              <div className="h-12 animate-pulse rounded-xl bg-gray-100" />
            ) : sessionsFailed ? (
              <div className="rounded-xl bg-[#FAFAFA] px-4 py-3 text-center">
                <p className="text-xs text-gray-500">
                  No se pudieron cargar las sesiones activas.
                </p>
                <button
                  type="button"
                  onClick={() => refetchSessions()}
                  className="mt-1.5 text-xs font-semibold text-[#0060ad] hover:underline"
                >
                  Reintentar
                </button>
              </div>
            ) : (activeSessions ?? []).length === 0 ? (
              <p className="text-xs text-gray-400">No se encontraron sesiones activas.</p>
            ) : (
              <div className="space-y-2">
                {(activeSessions ?? []).map((sess) => (
                  <div
                    key={sess.id}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-gray-100 bg-[#FAFAFA] px-4 py-2.5 text-xs"
                  >
                    <div className="min-w-0 flex-1">
                      <p className="truncate font-semibold text-[#1a1a1a]">
                        {sess.label || 'Sesión de navegador'}
                        {sess.is_current && (
                          <span className="ml-2 rounded-full bg-green-50 px-2 py-0.5 text-[10px] font-semibold text-green-700">
                            Actual
                          </span>
                        )}
                      </p>
                      <p className="text-[11px] text-gray-400">
                        Iniciada {relativeTime(sess.created_at)}
                      </p>
                    </div>
                    <button
                      type="button"
                      onClick={() => handleRevokeSession(sess.id, sess.is_current)}
                      disabled={revokingId === sess.id}
                      className="inline-flex items-center gap-1 text-xs font-semibold text-red-600 hover:underline disabled:opacity-50"
                    >
                      <Trash2 size={12} />
                      {sess.is_current ? 'Salir' : 'Revocar'}
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </SectionCard>

      {/* ── 4. Sesión ───────────────────────────────────────────────────────── */}
      <SectionCard title="Sesión">
        <button
          onClick={logout}
          className="flex w-full items-center justify-center rounded-xl bg-red-600 px-5 py-3.5 text-sm font-bold text-white hover:bg-red-700 transition-colors"
        >
          Cerrar Sesión
        </button>
      </SectionCard>

      {/* ── Modals ──────────────────────────────────────────────────────────── */}
      {showAddBank && <AddBankModal onClose={() => setShowAddBank(false)} />}

      {disconnectTarget && (
        <DisconnectModal
          connection={disconnectTarget}
          onConfirm={handleDisconnect}
          onDownloadCsv={() => handleDownloadConnectionCsv(disconnectTarget)}
          onCancel={() => setDisconnectTarget(null)}
          isPending={disconnectBank.isPending}
          isExporting={exportingId === disconnectTarget.id}
          error={
            disconnectBank.isError
              ? disconnectBank.error.message || 'No se pudo desvincular el banco.'
              : null
          }
        />
      )}

      <BankConnectedToast />

      {/* ── Toast ───────────────────────────────────────────────────────────── */}
      {toast && (
        <Toast {...toast} onClose={() => setToast(null)} />
      )}
    </div>
  );
}
