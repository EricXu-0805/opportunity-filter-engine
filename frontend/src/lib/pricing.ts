// The prices and terms a student is shown before buying. An order is written
// and confirmed at backend/lib/payments.py PACKAGE_CATALOG, not at these
// values; tests/test_pricing_parity.py fails when the two differ.

export interface PricingPackage {
  id: 'single_email' | 'full_package';
  amountCents: number;
  currency: 'usd';
  /** How many professors or labs the package covers. */
  labs: number;
}

export type PackageId = PricingPackage['id'];

export const PACKAGES: readonly PricingPackage[] = [
  { id: 'single_email', amountCents: 990, currency: 'usd', labs: 1 },
  { id: 'full_package', amountCents: 4900, currency: 'usd', labs: 5 },
];

// The two numbers the Terms (section 7) say are shown before any purchase.
export const FULFILLMENT_BUSINESS_DAYS = 3;
export const REFUND_WINDOW_DAYS = 7;

export function packageById(id: string | null | undefined): PricingPackage | undefined {
  return PACKAGES.find((p) => p.id === id);
}

export function formatPrice(amountCents: number): string {
  return `$${(amountCents / 100).toFixed(2)}`;
}
