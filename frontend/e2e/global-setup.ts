import { writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { STORAGE_KEYS } from '../src/lib/storage-keys';

// The one-time school question (SchoolConfirmGate) is a full-viewport modal on
// every page but the home page, and it intercepts every pointer event until it
// is answered. So each test context starts as a browser that has already
// confirmed the default school. A spec about a brand-new browser opts out with
// test.use({ storageState: { cookies: [], origins: [] } }); `undefined` falls
// back to this state.
export default function globalSetup(): void {
  const port = Number(process.env.E2E_PORT ?? 3100);
  const state = {
    cookies: [],
    origins: [
      {
        origin: `http://127.0.0.1:${port}`,
        localStorage: [
          { name: STORAGE_KEYS.ONBOARDING_SEEN, value: '1' },
          {
            name: STORAGE_KEYS.SCHOOL_CONFIRMED,
            value: JSON.stringify({ slug: 'uiuc', ts: '2026-01-01T00:00:00.000Z' }),
          },
        ],
      },
    ],
  };
  writeFileSync(join(__dirname, '.storage-state.json'), JSON.stringify(state));
}
