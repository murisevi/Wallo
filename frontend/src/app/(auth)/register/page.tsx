'use client';

import { useState, type FormEvent } from 'react';
import Link from 'next/link';
import { useAuth } from '@/providers/auth-provider';
import { ApiError, NetworkError } from '@/lib/api';

export default function RegisterPage() {
  const { register } = useAuth();
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);

  // The inputs are uncontrolled so that whatever is typed or autofilled before React
  // loads is kept. They have no "name": a native submit would put them in the URL.
  async function handleSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const fields = e.currentTarget.elements;
    const valueOf = (id: string) => (fields.namedItem(id) as HTMLInputElement).value;
    setError('');
    setLoading(true);
    try {
      await register({
        email: valueOf('email'),
        name: valueOf('name'),
        password: valueOf('password'),
      });
    } catch (err) {
      if (err instanceof ApiError || err instanceof NetworkError) {
        setError(err.message);
      } else {
        setError('Ha ocurrido un error inesperado');
      }
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="flex min-h-full flex-1 flex-col items-center justify-center px-6 py-16 bg-[#faf9f8]">
      <div className="w-full max-w-md rounded-3xl bg-white p-10 shadow-card-lg">
        {/* Logo */}
        <div className="mb-8 text-center">
          <p className="text-3xl font-extrabold tracking-tight text-[#0060ad]">Wallo</p>
          <p className="mt-1 text-sm text-[#5d605f]">Tus finanzas, bajo control.</p>
        </div>

        <form onSubmit={handleSubmit} className="space-y-5">
          {error && (
            <div className="rounded-2xl bg-red-50 px-4 py-3 text-sm text-red-700">{error}</div>
          )}

          <div>
            <label htmlFor="name" className="block text-sm font-semibold text-[#303333] mb-1.5">
              Nombre completo
            </label>
            <input
              id="name"
              type="text"
              required
              autoComplete="name"
              className="block w-full rounded-xl bg-[#f3f4f3] px-4 py-3 text-sm text-[#303333] placeholder:text-[#5d605f]/60 outline-none ring-1 ring-transparent focus:ring-2 focus:ring-[#0060ad]/20 transition-all"
              placeholder="Tu nombre"
            />
          </div>

          <div>
            <label htmlFor="email" className="block text-sm font-semibold text-[#303333] mb-1.5">
              Correo electrónico
            </label>
            <input
              id="email"
              type="email"
              required
              autoComplete="email"
              className="block w-full rounded-xl bg-[#f3f4f3] px-4 py-3 text-sm text-[#303333] placeholder:text-[#5d605f]/60 outline-none ring-1 ring-transparent focus:ring-2 focus:ring-[#0060ad]/20 transition-all"
              placeholder="tu@email.com"
            />
          </div>

          <div>
            <label htmlFor="password" className="block text-sm font-semibold text-[#303333] mb-1.5">
              Contraseña
            </label>
            <input
              id="password"
              type="password"
              required
              autoComplete="new-password"
              className="block w-full rounded-xl bg-[#f3f4f3] px-4 py-3 text-sm text-[#303333] placeholder:text-[#5d605f]/60 outline-none ring-1 ring-transparent focus:ring-2 focus:ring-[#0060ad]/20 transition-all"
            />
          </div>

          <button
            type="submit"
            disabled={loading}
            className="mt-2 w-full rounded-full bg-gradient-to-r from-[#0060ad] to-[#68abff] px-4 py-3 text-sm font-bold text-white shadow-sm hover:opacity-90 disabled:opacity-50 disabled:cursor-not-allowed transition-all"
          >
            {loading ? 'Creando cuenta…' : 'Crear cuenta'}
          </button>
        </form>

        <p className="mt-8 text-center text-sm text-[#5d605f]">
          ¿Ya tienes cuenta?{' '}
          <Link href="/login" className="font-semibold text-[#0060ad] hover:text-[#68abff] transition-colors">
            Inicia sesión
          </Link>
        </p>
      </div>
    </div>
  );
}
