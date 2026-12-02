import { test } from '@e2e-dev/web';
import { expect } from 'e2e';

test('x', async ({ app, browser }) => {
  await app.open('/home');
  await app.open(`/login?u=${process.env.E2E_USER}`);
});
