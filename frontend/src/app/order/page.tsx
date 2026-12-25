import type { Metadata } from 'next';
import { Suspense } from 'react';
import OrderClient from './OrderClient';

// A signed-in account's own orders: nothing here for a crawler.
export const metadata: Metadata = {
  title: 'Order',
  robots: { index: false },
};

export default function OrderPage() {
  return (
    <Suspense fallback={null}>
      <OrderClient />
    </Suspense>
  );
}
