'use client';

import { useState, type FormEvent } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import { useAuth } from '@/providers/auth-provider';
import { ApiError, NetworkError } from '@/lib/api';
import { MAX_PASSWORD_BYTES, MIN_PASSWORD_CHARS, passwordProblem } from '@/lib/password';
import { queries } from '@/lib/queries';

export default function RegisterPage() {
  const { register } = useAuth();
  const [error, setError] = useState('');
  const [passwordHint, setPasswordHint] = useState('');
  const [loading, setLoading] = useState(false);
  const { data: registration, isPending, refetch } = useQuery(queries.registration());

  // The inputs have no "name": a native submit would put them in the URL.
  async function handleSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const fields = e.currentTarget.elements;
    const valueOf = (id: string) => (fields.namedItem(id) as HTMLInputElement).value;
    const pwd = valueOf('password');
    const clientErr = passwordProblem(pwd);
    if (clientErr) {
      setError(clientErr);
      return;
    }
    setError('');
    setLoading(true);
    try {
      await register({
        email: valueOf('email'),
        name: valueOf('name'),
        password: pwd,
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

        {isPending ? (
          <div className="flex justify-center py-16" role="status" aria-label="Cargando">
            <Loader2 size={28} className="animate-spin text-[#0060ad]" />
          </div>
        ) : !registration ? (
          <div className="space-y-4 text-center">
            <div className="rounded-2xl bg-red-50 px-5 py-4 text-sm text-red-700">
              No hemos podido comprobar si el registro está abierto. Revisa tu conexión e
              inténtalo de nuevo.
            </div>
            <button
              type="button"
              onClick={() => void refetch()}
              className="rounded-full bg-[#f3f4f3] px-6 py-2.5 text-sm font-semibold text-[#303333] hover:bg-[#edeeed] transition-colors"
            >
              Reintentar
            </button>
          </div>
        ) : !registration.registration_open ? (
          <div className="space-y-4 text-center">
            <div className="rounded-2xl bg-[#f3f4f3] px-5 py-4 text-sm text-[#303333]">
              El registro público está cerrado en esta instancia de Wallo.
            </div>
            <p className="text-xs text-[#5d605f]">
              Para el alta inicial del propietario, genera un token de un solo uso desde el entorno local.
            </p>
            <Link
              href="/login"
              className="inline-block rounded-full bg-gradient-to-r from-[#0060ad] to-[#68abff] px-6 py-2.5 text-sm font-bold text-white shadow-sm hover:opacity-90 transition-all"
            >
              Ir a iniciar sesión
            </Link>
          </div>
        ) : (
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
              minLength={MIN_PASSWORD_CHARS}
              autoComplete="new-password"
              onChange={(e) =>
                setPasswordHint(e.target.value ? (passwordProblem(e.target.value) ?? '') : '')
              }
              className="block w-full rounded-xl bg-[#f3f4f3] px-4 py-3 text-sm text-[#303333] placeholder:text-[#5d605f]/60 outline-none ring-1 ring-transparent focus:ring-2 focus:ring-[#0060ad]/20 transition-all"
            />
            <p className="mt-1.5 text-xs text-[#5d605f]">
              {passwordHint ||
                `Mínimo ${MIN_PASSWORD_CHARS} caracteres (máximo ${MAX_PASSWORD_BYTES} bytes UTF-8). Se permite pegar desde un gestor.`}
            </p>
          </div>

          <button
            type="submit"
            disabled={loading}
            className="mt-2 w-full rounded-full bg-gradient-to-r from-[#0060ad] to-[#68abff] px-4 py-3 text-sm font-bold text-white shadow-sm hover:opacity-90 disabled:opacity-50 disabled:cursor-not-allowed transition-all"
          >
            {loading ? 'Creando cuenta…' : 'Crear cuenta'}
          </button>
        </form>
        )}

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
