/** The rules of the server for a new password, to explain them while typing. */
export const MIN_PASSWORD_CHARS = 15;
export const MAX_PASSWORD_BYTES = 72;

export function measurePassword(value: string): { chars: number; bytes: number } {
  return {
    // Characters as the server counts them: `length` gives two for an emoji.
    chars: Array.from(value).length,
    bytes: new TextEncoder().encode(value).length,
  };
}

/** Why the server would refuse it, or null. It also refuses the best-known ones. */
export function passwordProblem(value: string): string | null {
  const { chars, bytes } = measurePassword(value);
  if (chars < MIN_PASSWORD_CHARS) {
    return `Mínimo ${MIN_PASSWORD_CHARS} caracteres (llevas ${chars}).`;
  }
  if (bytes > MAX_PASSWORD_BYTES) {
    return `Máximo ${MAX_PASSWORD_BYTES} bytes UTF-8 (llevas ${bytes}). Las tildes y los emojis ocupan más de uno.`;
  }
  return null;
}
