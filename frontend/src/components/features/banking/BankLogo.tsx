'use client';

import { useState } from 'react';
import Image from 'next/image';
import { Building2 } from 'lucide-react';
import { usableLogo } from '@/lib/countries';

interface BankLogoProps {
  logo: string | null;
  size: number;
}

/**
 * The logo of a bank, or an icon if there is none, it cannot be downloaded or the content
 * policy blocks its origin. The name is always next to it, so it is not repeated.
 */
export function BankLogo({ logo, size }: BankLogoProps) {
  const [failed, setFailed] = useState<string | null>(null);
  const src = usableLogo(logo);
  const box = { width: size, height: size };

  if (!src || src === failed) {
    return (
      <div
        style={box}
        className="flex shrink-0 items-center justify-center rounded-xl bg-[#f3f4f3]"
      >
        <Building2 size={Math.round(size / 2.2)} className="text-[#5d605f]" />
      </div>
    );
  }
  return (
    <Image
      src={src}
      alt=""
      {...box}
      style={box}
      className="shrink-0 rounded-xl object-contain"
      onError={() => setFailed(src)}
      unoptimized
    />
  );
}
