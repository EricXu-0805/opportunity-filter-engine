import { describe, expect, it } from 'vitest';
import { formatPrice, PACKAGES, packageById } from './pricing';

describe('pricing', () => {
  it('lists the two packages in the order they are shown', () => {
    expect(PACKAGES.map((p) => p.id)).toEqual(['single_email', 'full_package']);
    expect(packageById('single_email')).toMatchObject({ amountCents: 990, currency: 'usd', labs: 1 });
    expect(packageById('full_package')).toMatchObject({ amountCents: 4900, currency: 'usd', labs: 5 });
  });

  it('knows no package outside the list', () => {
    expect(packageById('free_lunch')).toBeUndefined();
    expect(packageById(null)).toBeUndefined();
    expect(packageById(undefined)).toBeUndefined();
  });

  it('formats cents as dollars with two decimals', () => {
    expect(formatPrice(990)).toBe('$9.90');
    expect(formatPrice(4900)).toBe('$49.00');
    expect(formatPrice(980)).toBe('$9.80');
  });
});
