import type { Metadata } from 'next';
import { notFound } from 'next/navigation';
import { Suspense } from 'react';
import { RELEASE_SCOPE } from '@/lib/release-scope';
import OrderClient from './OrderClient';

// A signed-in account's own orders: nothing here for a crawler. Closed, the
// page does not name itself either (see pricing/page.tsx).
export function generateMetadata(): Metadata {
  return RELEASE_SCOPE.payments ? { title: 'Order', robots: { index: false } } : {};
}

export default function OrderPage() {
  if (!RELEASE_SCOPE.payments) notFound();

  return (
    <Suspense fallback={null}>
      <OrderClient />
    </Suspense>
  );
}
