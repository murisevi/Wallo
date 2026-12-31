'use client';

import { useRef, useState } from 'react';
import { Search, X } from 'lucide-react';

interface MovementSearchProps {
  /** The text of the list that is shown. */
  applied: string;
  onApply: (text: string) => void;
}

/**
 * The search box of a phone. There is no button for it: it searches when the keyboard goes
 * away, with its key or without it. What is being written stays here, so that the list is
 * not drawn again with each letter.
 */
export function MovementSearch({ applied, onApply }: MovementSearchProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [text, setText] = useState(applied);
  const [lastApplied, setLastApplied] = useState(applied);
  if (lastApplied !== applied) {
    setLastApplied(applied);
    setText(applied);
  }

  function apply(next: string) {
    if (next.trim() !== applied) onApply(next);
  }

  return (
    <form
      role="search"
      onSubmit={(event) => {
        event.preventDefault();
        inputRef.current?.blur();
      }}
      className="relative"
    >
      <Search
        size={18}
        aria-hidden="true"
        className="pointer-events-none absolute top-1/2 left-3.5 -translate-y-1/2 text-[#5d605f]"
      />
      <input
        ref={inputRef}
        type="search"
        enterKeyHint="search"
        autoComplete="off"
        aria-label="Buscar movimientos"
        placeholder="Comercio o concepto"
        value={text}
        onChange={(event) => setText(event.target.value)}
        onBlur={() => apply(text)}
        className="h-12 w-full appearance-none rounded-2xl bg-white pr-12 pl-11 text-base text-[#303333] shadow-card outline-none placeholder:text-[#5d605f] focus:ring-2 focus:ring-[#0060ad]/40 [&::-webkit-search-cancel-button]:hidden"
      />
      {text && (
        <button
          type="button"
          aria-label="Borrar la búsqueda"
          // Leaving the box would search first for what is going to be deleted.
          onMouseDown={(event) => event.preventDefault()}
          onClick={() => {
            setText('');
            apply('');
          }}
          className="absolute top-0.5 right-0.5 flex h-11 w-11 items-center justify-center rounded-xl text-[#5d605f]"
        >
          <X size={18} aria-hidden="true" />
        </button>
      )}
    </form>
  );
}
