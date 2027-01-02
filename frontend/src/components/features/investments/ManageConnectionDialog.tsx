'use client';

import { useState, type FormEvent } from 'react';
import { AlertCircle, Trash2, X } from 'lucide-react';
import { CloseButton, DialogFields, ModalDialog } from '@/components/features/ModalDialog';
import { useHasChanged } from '@/hooks/useHasChanged';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useDisconnectBroker, useUpdateConnection } from '@/hooks/useInvestments';
import { useModalDialog } from '@/hooks/useModalDialog';
import type { InvestmentConnectionResponse } from '@/types/investments';
import { BrokerDisconnectNotice } from './BrokerDisconnectNotice';
import { formatFullDate, validateQueryId, validateToken } from './format';

interface ManageConnectionDialogProps {
  connection: InvestmentConnectionResponse;
  onClose: () => void;
}

export function ManageConnectionDialog({
  connection,
  onClose,
}: ManageConnectionDialogProps) {
  const { problem } = useAmountText();
  const { dialogRef, titleId, close } = useModalDialog();
  const [token, setToken] = useState('');
  const [queryId, setQueryId] = useState(connection.query_id);
  const [expiresAt, setExpiresAt] = useState(connection.token_expires_at ?? '');
  const [validationError, setValidationError] = useState<string | null>(null);
  const [confirmDisconnect, setConfirmDisconnect] = useState(false);

  const updateConnection = useUpdateConnection();
  const disconnectBroker = useDisconnectBroker();
  const hasChanges = useHasChanged(token, queryId, expiresAt);

  function handleSave(e: FormEvent) {
    e.preventDefault();
    setValidationError(null);

    const trimmedToken = token.trim();
    const trimmedQueryId = queryId.trim();

    if (trimmedToken) {
      const tokenErr = validateToken(trimmedToken);
      if (tokenErr) {
        setValidationError(tokenErr);
        return;
      }
    }

    const queryErr = validateQueryId(trimmedQueryId);
    if (queryErr) {
      setValidationError(queryErr);
      return;
    }

    const queryChanged = trimmedQueryId !== connection.query_id;
    const expiryChanged = (expiresAt || null) !== connection.token_expires_at;

    if (!trimmedToken && !queryChanged && !expiryChanged) {
      close();
      return;
    }

    const payload: {
      token?: string;
      query_id?: string;
      token_expires_at?: string | null;
    } = {};
    if (trimmedToken) payload.token = trimmedToken;
    if (queryChanged) payload.query_id = trimmedQueryId;
    if (trimmedToken || expiryChanged) {
      payload.token_expires_at = expiresAt || null;
    }

    const shouldResync = Boolean(trimmedToken && connection.status === 'error') || queryChanged;

    updateConnection.mutate({ data: payload, resync: shouldResync }, { onSuccess: close });
  }

  function handleDisconnect() {
    disconnectBroker.mutate(undefined, {
      onSuccess: close,
    });
  }

  const errorMessage =
    validationError ??
    (updateConnection.isError
      ? updateConnection.error instanceof Error
        ? updateConnection.error.message
        : 'No se pudo actualizar la conexión.'
      : disconnectBroker.isError
        ? disconnectBroker.error instanceof Error
          ? disconnectBroker.error.message
          : 'No se pudo desconectar la cuenta.'
        : null);

  return (
    <ModalDialog
      dialogRef={dialogRef}
      titleId={titleId}
      onClose={onClose}
      hasChanges={hasChanges}
      busy={
        (updateConnection.isPending && 'Guardando los cambios…') ||
        (disconnectBroker.isPending && 'Desconectando Interactive Brokers…')
      }
      className="sheet m-auto max-h-[calc(100dvh-2rem)] w-[calc(100vw-2rem)] max-w-md overflow-y-auto rounded-3xl bg-white p-0 shadow-card-lg backdrop:bg-[#303333]/35 backdrop:backdrop-blur-sm"
    >
      <div className="p-6">
        <div className="sheet-head flex items-start justify-between gap-4">
          <div>
            <h2
              id={titleId}
              className="text-lg font-bold text-[#303333]"
            >
              Gestionar conexión
            </h2>
            <p className="mt-0.5 text-xs text-[#5d605f]">
              Interactive Brokers · Consulta {connection.query_id}
              {connection.token_expires_at &&
                ` · Caduca el ${formatFullDate(connection.token_expires_at)}`}
            </p>
          </div>
          <CloseButton
            aria-label="Cerrar"
            className="rounded-full p-1.5 text-[#5d605f] hover:bg-[#f3f4f3] hover:text-[#303333] transition-colors"
          >
            <X size={18} />
          </CloseButton>
        </div>

        <div className="sheet-body">
          {errorMessage && (
          <div
            role="alert"
            className="mt-4 flex items-start gap-2 rounded-2xl bg-red-50 px-4 py-3 text-xs text-red-700"
          >
            <AlertCircle size={15} className="mt-0.5 shrink-0" />
            <span>{problem(errorMessage)}</span>
          </div>
        )}

        <form onSubmit={handleSave} className="mt-5 space-y-4" autoComplete="off">
          <DialogFields className="space-y-4">
            <div>
              <label
                htmlFor="manage-token"
                className="block text-xs font-semibold uppercase tracking-wider text-[#5d605f]"
              >
                Nuevo token Flex
              </label>
              <input
                id="manage-token"
                name="manage-ibkr-token"
                type="password"
                autoComplete="off"
                spellCheck={false}
                inputMode="numeric"
                value={token}
                onChange={(e) => setToken(e.target.value)}
                placeholder="Déjalo vacío para mantener el actual"
                className="mt-1.5 w-full rounded-2xl bg-[#faf9f8] px-4 py-2.5 text-sm text-[#303333] ring-1 ring-[#b0b2b1]/20 focus:bg-white focus:outline-none focus:ring-4 focus:ring-[#0060ad]/20"
              />
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div>
                <label
                  htmlFor="manage-query-id"
                  className="block text-xs font-semibold uppercase tracking-wider text-[#5d605f]"
                >
                  ID de consulta
                </label>
                <input
                  id="manage-query-id"
                  name="manage-query-id"
                  type="text"
                  autoComplete="off"
                  inputMode="numeric"
                  required
                  value={queryId}
                  onChange={(e) => setQueryId(e.target.value)}
                  className="mt-1.5 w-full rounded-2xl bg-[#faf9f8] px-4 py-2.5 text-sm text-[#303333] ring-1 ring-[#b0b2b1]/20 focus:bg-white focus:outline-none focus:ring-4 focus:ring-[#0060ad]/20"
                />
              </div>

              <div>
                <label
                  htmlFor="manage-expires-at"
                  className="block text-xs font-semibold uppercase tracking-wider text-[#5d605f]"
                >
                  Caducidad del token
                </label>
                <input
                  id="manage-expires-at"
                  name="manage-expires-at"
                  type="date"
                  value={expiresAt}
                  onChange={(e) => setExpiresAt(e.target.value)}
                  className="mt-1.5 w-full rounded-2xl bg-[#faf9f8] px-4 py-2.5 text-sm text-[#303333] ring-1 ring-[#b0b2b1]/20 focus:bg-white focus:outline-none focus:ring-4 focus:ring-[#0060ad]/20"
                />
              </div>
            </div>

          </DialogFields>

          <div className="flex justify-end gap-2 pt-1">
            <CloseButton className="rounded-full bg-[#f3f4f3] px-5 py-2 text-sm font-medium text-[#303333] hover:bg-[#edeeed] transition-colors">
              Cancelar
            </CloseButton>
            <button
              type="submit"
              disabled={updateConnection.isPending || disconnectBroker.isPending}
              className="rounded-full bg-gradient-to-br from-[#0060ad] to-[#68abff] px-6 py-2 text-sm font-semibold text-white hover:opacity-95 disabled:opacity-60 transition-opacity"
            >
              {updateConnection.isPending ? 'Guardando…' : 'Guardar cambios'}
            </button>
          </div>
        </form>

        {/* Disconnect section */}
        <DialogFields className="mt-6 rounded-2xl bg-[#faf9f8] p-4">
          {!confirmDisconnect ? (
            <button
              type="button"
              onClick={() => setConfirmDisconnect(true)}
              className="inline-flex items-center gap-2 text-xs font-semibold text-red-600 hover:text-red-700 transition-colors"
            >
              <Trash2 size={14} />
              Desconectar Interactive Brokers
            </button>
          ) : (
            <div className="space-y-3">
              <BrokerDisconnectNotice />
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={() => setConfirmDisconnect(false)}
                  className="flex-1 rounded-full bg-[#f3f4f3] py-2 text-xs font-medium text-[#303333] hover:bg-[#edeeed] transition-colors"
                >
                  Cancelar
                </button>
                <button
                  type="button"
                  onClick={handleDisconnect}
                  disabled={disconnectBroker.isPending}
                  className="flex-1 rounded-full bg-red-600 py-2 text-xs font-semibold text-white hover:bg-red-700 disabled:opacity-60 transition-colors"
                >
                  {disconnectBroker.isPending ? 'Desconectando…' : 'Desconectar'}
                </button>
              </div>
            </div>
          )}
        </DialogFields>
        </div>
      </div>
    </ModalDialog>
  );
}
