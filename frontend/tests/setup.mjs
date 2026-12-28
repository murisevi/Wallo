// Lets Node run the TypeScript sources: resolves the "@/" alias and the missing extensions.
import { existsSync } from 'node:fs';
import { registerHooks } from 'node:module';
import { fileURLToPath, pathToFileURL } from 'node:url';

const SRC = new URL('../src/', import.meta.url);

registerHooks({
  resolve(specifier, context, nextResolve) {
    const url = specifier.startsWith('@/')
      ? new URL(specifier.slice(2), SRC)
      : specifier === './browser' || specifier === '../next.config'
        ? new URL(specifier, import.meta.url)
        : null;
    if (!url) return nextResolve(specifier, context);
    const base = fileURLToPath(url);
    const file = [`${base}.ts`, `${base}/index.ts`].find((path) => existsSync(path));
    return nextResolve(file ? pathToFileURL(file).href : specifier, context);
  },
});
