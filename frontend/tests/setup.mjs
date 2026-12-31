// Lets Node run the TypeScript/TSX sources: resolves the "@/" alias, missing extensions and JSX.
import { existsSync, readFileSync } from 'node:fs';
import { registerHooks } from 'node:module';
import { fileURLToPath, pathToFileURL } from 'node:url';

const SRC = new URL('../src/', import.meta.url);
const STUB_PREFIX = new URL('./__stub__/', import.meta.url).href;
let tsModule;

const COMPONENT_STUBS = {
  'next/link': `
    import React from 'react';
    export default function Link({ href, children, ...props }) {
      return React.createElement('a', { href, ...props }, children);
    }
  `,
  'next/navigation': `
    import { useMemo, useSyncExternalStore } from 'react';
    const NAV_EVENT = '__wallo_test_nav__';
    function subscribe(listener) {
      if (typeof window === 'undefined') return () => undefined;
      window.addEventListener(NAV_EVENT, listener);
      window.addEventListener('popstate', listener);
      return () => {
        window.removeEventListener(NAV_EVENT, listener);
        window.removeEventListener('popstate', listener);
      };
    }
    function snapshot() {
      if (typeof globalThis.__TEST_SEARCH__ === 'string') return globalThis.__TEST_SEARCH__;
      return typeof window !== 'undefined' ? window.location.search.replace(/^\\?/, '') : '';
    }
    export function useSearchParams() {
      const search = useSyncExternalStore(subscribe, snapshot, snapshot);
      return useMemo(() => new URLSearchParams(search), [search]);
    }
  `,
  '@/providers/auth-provider': `
    export function useAuth() {
      return { user: { id: 'u1', email: 'ana@example.com', name: 'Ana', currency: 'EUR' } };
    }
  `,
};

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (globalThis.__WALLO_COMPONENT_STUBS__ && specifier in COMPONENT_STUBS) {
      return { url: `${STUB_PREFIX}${encodeURIComponent(specifier)}.mjs`, shortCircuit: true };
    }
    let url = null;
    if (specifier.startsWith('@/')) {
      url = new URL(specifier.slice(2), SRC);
    } else if (specifier === './browser' || specifier === '../next.config') {
      url = new URL(specifier, import.meta.url);
    } else if (
      (specifier.startsWith('./') || specifier.startsWith('../')) &&
      context.parentURL?.startsWith(SRC.href)
    ) {
      url = new URL(specifier, context.parentURL);
    }
    if (!url) return nextResolve(specifier, context);
    const base = fileURLToPath(url);
    const file = [
      `${base}.ts`,
      `${base}.tsx`,
      `${base}/index.ts`,
      `${base}/index.tsx`,
    ].find((path) => existsSync(path));
    return nextResolve(file ? pathToFileURL(file).href : specifier, context);
  },
  load(url, context, nextLoad) {
    if (url.startsWith(STUB_PREFIX)) {
      const key = decodeURIComponent(url.slice(STUB_PREFIX.length, -4));
      return { format: 'module', source: COMPONENT_STUBS[key], shortCircuit: true };
    }
    if (!url.endsWith('.tsx')) return nextLoad(url, context);
    if (!tsModule) {
      // Lazy-load TypeScript only when a test imports a TSX component.
      tsModule = process.getBuiltinModule('module').createRequire(import.meta.url)('typescript');
    }
    const fileName = fileURLToPath(url);
    const source = readFileSync(fileName, 'utf8');
    const { outputText } = tsModule.transpileModule(source, {
      fileName,
      compilerOptions: {
        jsx: tsModule.JsxEmit.ReactJSX,
        module: tsModule.ModuleKind.ESNext,
        target: tsModule.ScriptTarget.ES2022,
      },
    });
    return { format: 'module', source: outputText, shortCircuit: true };
  },
});
