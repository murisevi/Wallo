'use client';

import {
  createContext,
  useContext,
  useEffectEvent,
  useLayoutEffect,
  useRef,
  useState,
  type ComponentProps,
  type Dispatch,
  type MouseEvent,
  type ReactNode,
  type RefObject,
  type SetStateAction,
} from 'react';
import { createPortal } from 'react-dom';
import { Loader2 } from 'lucide-react';
import { guardBack, whenUnguarded } from '@/lib/back-guard';
import { CLOSED_BY_WALLO, closeDialog, useModalDialog } from '@/hooks/useModalDialog';

interface Operation {
  message: string;
  /** Going back gives it up, instead of waiting for it. */
  canGoBack: boolean;
}

/** What is asked on top of a window: to wait, or how it would be left. */
interface Question {
  leave: (() => void) | null;
}

interface DialogContextValue {
  askToLeave: (leave?: () => void, loses?: boolean) => void;
  isBusy: boolean;
  setOperations: Dispatch<SetStateAction<Operation[]>>;
  setDrafts: Dispatch<SetStateAction<number>>;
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
 * Every window of Wallo, opened by useModalDialog. Escape, a touch outside, each
 * <CloseButton>, its links and going back leave it in the same way: at once if there is nothing
 * to lose, after asking if something is not saved, and not while it is doing something.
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
  const [drafts, setDrafts] = useState(0);
  const [question, setQuestion] = useState<Question | null>(null);
  const startedOutside = useRef(false);
  /** The link that the user said that they want to follow. */
  const followed = useRef<Element | null>(null);
  const doing = busy || operations.at(-1)?.message;
  const isBusy = Boolean(doing);
  const hasDraft = hasChanges || drafts > 0;
  useFocusWhile(isBusy, dialogRef);
  // It ended, well or not, while the user was reading that it was not over.
  if (question && !question.leave && !doing) setQuestion(null);
  // It began just after asking, e.g. Escape in the same instant as the save button.
  if (question?.leave && doing) setQuestion({ leave: null });

  function askToLeave(
    leave: () => void = () => closeDialog(dialogRef.current),
    loses: boolean = hasDraft,
  ) {
    if (doing) setQuestion({ leave: null });
    else if (loses) setQuestion({ leave });
    else leave();
  }

  const isGuarded = hasDraft || Boolean(busy) || operations.some(({ canGoBack }) => !canGoBack);
  const release = useRef<(() => void) | null>(null);
  const handleBack = useEffectEvent(() => askToLeave());
  useLayoutEffect(() => {
    if (!isGuarded) return;
    release.current = guardBack(() => handleBack());
    return () => release.current?.();
  }, [isGuarded]);

  /** A link to another section leaves the window too. */
  function handleLink(event: MouseEvent) {
    const link = (event.target as Element).closest('a');
    const isHere = link?.closest('dialog') === dialogRef.current;
    if (!link || !isHere || link.target === '_blank' || followed.current === link) return;
    if (!doing && !hasDraft) return;
    event.preventDefault();
    event.stopPropagation();
    askToLeave(() => {
      const follow = () => {
        followed.current = link;
        link.click();
        followed.current = null;
      };
      whenUnguarded(follow, { force: true });
    });
  }

  function handleEscape() {
    if (onEscape && !doing) onEscape();
    else askToLeave();
  }

  return (
    <DialogContext value={{ askToLeave, isBusy, setOperations, setDrafts }}>
      <dialog
        {...rest}
        ref={dialogRef}
        aria-labelledby={titleId}
        className={`${className} outline-none`}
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
          if (dialog.returnValue !== CLOSED_BY_WALLO && (doing || hasDraft)) {
            dialog.showModal();
            askToLeave();
            return;
          }
          release.current?.();
          onClose();
        }}
        onClickCapture={handleLink}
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

/**
 * While it works its fields cannot be used, and what had the focus loses it: without any, a
 * browser may not even hear Escape. The window has it meanwhile, and then gives it back.
 */
function useFocusWhile(isBusy: boolean, dialogRef: RefObject<HTMLDialogElement | null>): void {
  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    const before = document.activeElement;
    if (!isBusy || !dialog || !(before instanceof HTMLElement)) return;
    if (!dialog.contains(before) || !before.matches(':disabled')) return;
    dialog.tabIndex = -1;
    dialog.focus({ preventScroll: true });
    return () => {
      // Once its fields can be used again, and nothing is asked over it.
      queueMicrotask(() => {
        const active = document.activeElement;
        if (!dialog.open || (active && active !== document.body && active !== dialog)) return;
        before.focus({ preventScroll: true });
        if (document.activeElement !== before) dialog.focus({ preventScroll: true });
      });
    };
  }, [isBusy, dialogRef]);
}

interface CloseButtonProps extends Omit<ComponentProps<'button'>, 'type' | 'onClick'> {
  /** It leaves only a part of the window, for example a form. */
  onLeave?: () => void;
  /** Whether there is something not saved in that part. */
  hasChanges?: boolean;
}

/**
 * The cross or "Cancelar" of a ModalDialog, and what shows and hides a form in it. Out of
 * <DialogFields>, to say why it has to wait.
 */
export function CloseButton({ onLeave, hasChanges, ...props }: CloseButtonProps) {
  const dialog = useContext(DialogContext);
  return (
    <button {...props} type="button" onClick={() => dialog?.askToLeave(onLeave, hasChanges)} />
  );
}

/**
 * What can be written or pressed in a ModalDialog. While it does something, nothing of it can:
 * what is written then would be lost when it ends and the window closes.
 */
export function DialogFields({ className = 'contents', children }: { className?: string; children: ReactNode }) {
  const isBusy = useContext(DialogContext)?.isBusy;
  return (
    <fieldset disabled={isBusy} className={`min-w-0 ${className}`}>
      {children}
    </fieldset>
  );
}

/**
 * For what is inside a ModalDialog and does something: what it is, or nothing. With
 * `canGoBack`, going back leaves the page without waiting for it.
 */
export function useDialogOperation(message: string | false | null, canGoBack = false): void {
  const setOperations = useContext(DialogContext)?.setOperations;
  // At once: the next thing may be Escape.
  useLayoutEffect(() => {
    if (!setOperations || !message) return;
    const operation = { message, canGoBack };
    setOperations((all) => [...all, operation]);
    return () => setOperations((all) => all.filter((one) => one !== operation));
  }, [setOperations, message, canGoBack]);
}

/** For what is inside a ModalDialog and has something written: leaving it asks first. */
export function useDialogDraft(hasDraft: boolean): void {
  const setDrafts = useContext(DialogContext)?.setDrafts;
  useLayoutEffect(() => {
    if (!setDrafts || !hasDraft) return;
    setDrafts((count) => count + 1);
    return () => setDrafts((count) => count - 1);
  }, [setDrafts, hasDraft]);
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
