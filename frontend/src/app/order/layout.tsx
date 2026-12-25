import { notFound } from 'next/navigation';
import { RELEASE_SCOPE } from '@/lib/release-scope';

export default function OrderReleaseGuard({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  if (!RELEASE_SCOPE.payments) notFound();
  return children;
}
