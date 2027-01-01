'use client';

import { useEffect, useState } from 'react';
import { loadCatalog } from '@/lib/catalogs';
import { bySlug } from '@/lib/schools';

type Catalog = Record<string, string[]>;

/**
 * The selected school's colleges and majors. Schools with a curated catalog
 * (per the registry) load theirs as a code-split chunk; a school without one
 * has `listed` false and takes college and major as typed text.
 */
export function useSchoolCatalog(slug: string): { catalog: Catalog | null | undefined; listed: boolean; loading: boolean } {
  const hasCatalog = !!bySlug(slug)?.catalog;
  // Keyed by slug so a resolved load for the previously selected school
  // can never paint the current one (rapid switching), even before the
  // cancellation guard drops the stale promise.
  const [loaded, setLoaded] = useState<{ slug: string; data: Catalog | null } | null>(null);

  useEffect(() => {
    if (!hasCatalog) return;
    let cancelled = false;
    loadCatalog(slug).then(
      (data) => { if (!cancelled) setLoaded({ slug, data }); },
      () => { if (!cancelled) setLoaded({ slug, data: null }); },
    );
    return () => { cancelled = true; };
  }, [slug, hasCatalog]);

  // undefined = catalog chunk still loading; null = none for this school.
  const catalog = loaded?.slug === slug ? loaded.data : undefined;
  const listed = hasCatalog && catalog !== null;
  return { catalog, listed, loading: listed && catalog === undefined };
}
