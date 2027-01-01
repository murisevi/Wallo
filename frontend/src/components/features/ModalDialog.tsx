'use client';

import {
  createContext,
  useContext,
  useEffect,
  useRef,
  useState,
  type ComponentProps,
  type Dispatch,
  type ReactNode,
  type RefObject,
  type SetStateAction,
} from 'react';
import { createPortal } from 'react-dom';
import { onlineManager } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import { CLOSED_BY_WALLO, closeDialog, useModalDialog } from '@/hooks/useModalDialog';

interface Operation {
  message: string;
}

/** What is asked on top of a window: to wait, or how it would be left. */
interface Question {
  leave: (() => void) | null;
}

interface DialogContextValue {
  askToLeave: (leave?: () => void) => void;
  setOperations: Dispatch<SetStateAction<Operation[]>>;
}

const DialogContext = createContext<DialogContextValue | null>(null);

interface ModalDialogProps {
  dialogRef: RefObject<HTMLDialogElement | null>;
  titleId: string;
  /** It is closed already. */
  onClose: () => void;
  /** There is something written that is not saved: leaving asks first. */
  hasChanges?: boolean;
  /** What it is doing, e.g. "Guardando los cambios…": it cannot be left until it ends. */
  busy?: string | false | null;
  /** What Escape does instead of closing, for example to go one step back. */
  onEscape?: () => void;
  className: string;
  'aria-describedby'?: string;
  children: ReactNode;
}

/**
 * Every window of Wallo, opened by useModalDialog. Escape, a touch outside and each
 * <CloseButton> leave it in the same way: at once if there is nothing to lose, after asking
 * if something is not saved, and not while it is doing something.
 */
export function ModalDialog({
  dialogRef,
  titleId,
  onClose,
  hasChanges = false,
  busy,
  onEscape,
  className,
  children,
  ...rest
}: ModalDialogProps) {
  const [operations, setOperations] = useState<Operation[]>([]);
  const [question, setQuestion] = useState<Question | null>(null);
  const startedOutside = useRef(false);
  const doing = busy || operations.at(-1)?.message;
  // It ended, well or not, while the user was reading that it was not over.
  if (question && !question.leave && !doing) setQuestion(null);
  // It began just after asking, e.g. Escape in the same instant as the save button.
  if (question?.leave && mustWait()) setQuestion({ leave: null });

  function mustWait() {
    // Without a connection nothing has been sent, and it may take long to come back.
    return Boolean(doing) && onlineManager.isOnline();
  }

  function askToLeave(leave: () => void = () => closeDialog(dialogRef.current)) {
    if (mustWait()) setQuestion({ leave: null });
    else if (hasChanges) setQuestion({ leave });
    else leave();
  }

  function handleEscape() {
    if (onEscape && !doing) onEscape();
    else askToLeave();
  }

  return (
    <DialogContext value={{ askToLeave, setOperations }}>
      <dialog
        {...rest}
        ref={dialogRef}
        aria-labelledby={titleId}
        className={className}
        onKeyDown={(event) => {
          // Before the browser does: Chrome asks only once (onCancel), and then closes it.
          const isHere = (event.target as Element).closest('dialog') === dialogRef.current;
          if (event.key !== 'Escape' || !isHere) return;
          event.preventDefault();
          handleEscape();
        }}
        onCancel={(event) => {
          if (event.target !== dialogRef.current) return;
          event.preventDefault();
          handleEscape();
        }}
        onClose={(event) => {
          // In React it also comes from a dialog opened inside, such as a new recurring charge.
          const dialog = dialogRef.current;
          if (!dialog || event.target !== dialog) return;
          if (dialog.returnValue !== CLOSED_BY_WALLO && (doing || hasChanges)) {
            dialog.showModal();
            askToLeave();
            return;
          }
          onClose();
        }}
        onPointerDown={(event) => {
          startedOutside.current = event.target === dialogRef.current;
        }}
        onClick={(event) => {
          // It may be inside a row that also reacts to clicks.
          event.stopPropagation();
          // Not when the user drags from inside, for example to select a text.
          if (startedOutside.current && event.target === dialogRef.current) askToLeave();
          startedOutside.current = false;
        }}
      >
        {children}
        {question && (
          <LeaveQuestion
            doing={question.leave ? null : doing || ''}
            // Only this question: the user may have been asked again before it is told.
            onStay={() => setQuestion((current) => (current === question ? null : current))}
            onLeave={question.leave}
          />
        )}
      </dialog>
    </DialogContext>
  );
}

/** The cross or "Cancelar" of a ModalDialog. With `onLeave`, it leaves only a part of it. */
export function CloseButton({
  onLeave,
  ...props
}: Omit<ComponentProps<'button'>, 'type' | 'onClick'> & { onLeave?: () => void }) {
  const dialog = useContext(DialogContext);
  return <button {...props} type="button" onClick={() => dialog?.askToLeave(onLeave)} />;
}

/** For what is inside a ModalDialog and does something: what it is, or nothing. */
export function useDialogOperation(message: string | false | null): void {
  const setOperations = useContext(DialogContext)?.setOperations;
  useEffect(() => {
    if (!setOperations || !message) return;
    const operation = { message };
    setOperations((all) => [...all, operation]);
    return () => setOperations((all) => all.filter((one) => one !== operation));
  }, [setOperations, message]);
}

interface LeaveQuestionProps {
  /** What the window is doing, or null to ask whether to lose what is not saved. */
  doing: string | null;
  onStay: () => void;
  onLeave: (() => void) | null;
}

function LeaveQuestion({ doing, onStay, onLeave }: LeaveQuestionProps) {
  const { dialogRef, titleId, close } = useModalDialog();
  // At once: its close event comes later, and the user may already be asking to leave again.
  function stay() {
    close();
    onStay();
  }
  return createPortal(
    <dialog
      ref={dialogRef}
      role="alertdialog"
      aria-labelledby={titleId}
      onKeyDown={(event) => {
        if (event.key !== 'Escape') return;
        event.preventDefault();
        stay();
      }}
      onClose={onStay}
      className="sheet m-auto w-[calc(100vw-2rem)] max-w-sm whitespace-normal rounded-2xl bg-white p-0 text-left shadow-2xl backdrop:bg-black/40"
    >
      <div className="p-6">
        <h2
          id={titleId}
          className="sheet-head flex items-center gap-2 text-base font-bold text-[#303333]"
        >
          {doing !== null && (
            <Loader2 size={18} aria-hidden="true" className="shrink-0 animate-spin text-[#0060ad]" />
          )}
          {doing ?? '¿Salir sin guardar?'}
        </h2>
        <p className="mt-1.5 text-sm text-[#5d605f]">
          {doing !== null
            ? 'Podrás cerrar la ventana cuando termine.'
            : 'Se perderán los cambios que has hecho.'}
        </p>
        <div className="sheet-actions mt-5 flex gap-3">
          <button
            type="button"
            onClick={stay}
            className="flex-1 rounded-xl bg-[#f3f4f3] py-2.5 text-sm font-semibold text-[#303333] transition-colors hover:bg-[#edeeed]"
          >
            {doing !== null ? 'Entendido' : 'Seguir editando'}
          </button>
          {onLeave && (
            <button
              type="button"
              onClick={() => {
                // First this one: under it, nothing can take the focus.
                stay();
                onLeave();
              }}
              className="flex-1 rounded-xl bg-red-600 py-2.5 text-sm font-semibold text-white transition-colors hover:bg-red-700"
            >
              Salir sin guardar
            </button>
          )}
        </div>
      </div>
    </dialog>,
    document.body,
  );
}
