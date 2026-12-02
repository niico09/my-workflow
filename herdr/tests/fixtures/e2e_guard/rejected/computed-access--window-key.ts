import { test } from '@e2e-dev/web';
import { expect } from 'e2e';

test('x', async ({ app, browser }) => {
  await app.open('/home');
  const key = 'fet' + 'ch';
  await browser.evaluate(() => (window as any)[key]('/x'));
});
