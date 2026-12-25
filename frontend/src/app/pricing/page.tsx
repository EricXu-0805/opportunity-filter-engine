import type { Metadata, ResolvingMetadata } from 'next';
import Link from 'next/link';
import { notFound } from 'next/navigation';
import { Check } from 'lucide-react';
import { getServerT } from '@/i18n/server';
import {
  formatPrice,
  FULFILLMENT_BUSINESS_DAYS,
  PACKAGES,
  REFUND_WINDOW_DAYS,
} from '@/lib/pricing';
import { RELEASE_SCOPE } from '@/lib/release-scope';
import { selfReferencingMetadata } from '@/lib/site';

const TITLE = 'Pricing';
const DESCRIPTION =
  'Matching on JoinALab is free. Pay only when you want a person to prepare an application for a lab you choose.';

const openMetadata = selfReferencingMetadata('/pricing', {
  title: TITLE,
  description: DESCRIPTION,
  openGraph: { title: `${TITLE} · JoinALab`, description: DESCRIPTION },
  twitter: { title: `${TITLE} · JoinALab`, description: DESCRIPTION },
});

// The layout's notFound() sets the 404 status and still leaves this page and
// its head in the response, so while closed the page refuses and names nothing.
export async function generateMetadata(props: unknown, parent: ResolvingMetadata): Promise<Metadata> {
  return RELEASE_SCOPE.payments ? openMetadata(props, parent) : {};
}

const INCLUDES = ['pricing.includes1', 'pricing.includes2', 'pricing.includes3'] as const;

export default async function PricingPage() {
  if (!RELEASE_SCOPE.payments) notFound();

  const t = await getServerT();
  const [contactBefore, contactAfter = ''] = t('pricing.termsContact').split('{link}');
  return (
    <div className="py-16 sm:py-20">
      <div className="max-w-3xl mx-auto px-4 sm:px-6 lg:px-8 text-center mb-12">
        <h1 className="text-[34px] sm:text-5xl font-bold text-gray-900 tracking-tight leading-[1.15]">
          {t('pricing.heroTitle')}
          <br />
          <span className="bg-gradient-to-r from-indigo-600 to-indigo-400 bg-clip-text text-transparent">
            {t('pricing.heroAccent')}
          </span>
        </h1>
        <p className="mt-6 text-lg text-gray-600 leading-relaxed max-w-2xl mx-auto">
          {t('pricing.heroSubtitle')}
        </p>
      </div>

      <div className="max-w-5xl mx-auto px-4 sm:px-6 lg:px-8">
        <ul className="grid gap-5 md:grid-cols-3">
          <li className="bg-white rounded-2xl shadow-[0_1px_8px_rgba(0,0,0,0.05)] p-7 flex flex-col">
            <h2 className="text-[15px] font-semibold text-gray-900">{t('pricing.freeName')}</h2>
            <p className="mt-3 text-4xl font-bold text-gray-900 tracking-tight">{t('pricing.freePrice')}</p>
            <p className="mt-4 text-[14px] text-gray-600 leading-relaxed flex-1">{t('pricing.freeDesc')}</p>
            <Link
              href="/"
              className="mt-6 inline-flex justify-center px-4 py-2.5 rounded-full text-sm font-medium text-gray-700 border border-gray-200 hover:bg-gray-50 transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-400"
            >
              {t('pricing.freeCta')}
            </Link>
          </li>

          {PACKAGES.map((pkg) => (
            <li
              key={pkg.id}
              data-testid={`package-${pkg.id}`}
              className="bg-white rounded-2xl shadow-[0_1px_8px_rgba(0,0,0,0.05)] p-7 flex flex-col"
            >
              <h2 className="text-[15px] font-semibold text-gray-900">{t(`pricing.packages.${pkg.id}.name`)}</h2>
              <p className="mt-3 text-4xl font-bold text-gray-900 tracking-tight">{formatPrice(pkg.amountCents)}</p>
              <p className="mt-1 text-[13px] text-gray-500">
                {t('pricing.perLab', { price: formatPrice(Math.round(pkg.amountCents / pkg.labs)) })}
              </p>
              <p className="mt-4 text-[14px] text-gray-600 leading-relaxed">{t(`pricing.packages.${pkg.id}.desc`)}</p>
              <p className="mt-5 text-[12px] font-semibold text-gray-500 uppercase tracking-wide">
                {t('pricing.includesTitle')}
              </p>
              <ul className="mt-2 space-y-2 flex-1">
                {INCLUDES.map((key) => (
                  <li key={key} className="flex items-start gap-2 text-[14px] text-gray-700">
                    <Check className="w-4 h-4 mt-0.5 text-indigo-600 shrink-0" aria-hidden="true" />
                    <span>{t(key)}</span>
                  </li>
                ))}
              </ul>
              <Link
                href={`/order?package=${pkg.id}`}
                className="mt-6 inline-flex justify-center px-4 py-2.5 rounded-full text-sm font-semibold text-white bg-indigo-600 hover:bg-indigo-700 transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-400 focus-visible:ring-offset-2"
              >
                {t('pricing.orderCta')}
              </Link>
            </li>
          ))}
        </ul>

        <section
          aria-labelledby="pricing-terms"
          className="mt-10 bg-white rounded-2xl shadow-[0_1px_8px_rgba(0,0,0,0.05)] p-7"
        >
          <h2 id="pricing-terms" className="text-[15px] font-semibold text-gray-900">
            {t('pricing.termsTitle')}
          </h2>
          <ul className="mt-4 space-y-3 text-[14px] text-gray-600 leading-relaxed">
            <li>{t('pricing.termsDelivery', { days: FULFILLMENT_BUSINESS_DAYS })}</li>
            <li>{t('pricing.termsCancel')}</li>
            <li>{t('pricing.termsRefund', { days: REFUND_WINDOW_DAYS })}</li>
            <li>{t('pricing.termsLimits')}</li>
            <li>
              {contactBefore}
              <Link
                href="/terms"
                className="text-indigo-600 hover:text-indigo-700 underline underline-offset-2"
              >
                {t('pricing.termsLink')}
              </Link>
              {contactAfter}
            </li>
          </ul>
        </section>
      </div>
    </div>
  );
}
