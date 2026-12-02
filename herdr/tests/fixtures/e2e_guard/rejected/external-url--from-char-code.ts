import { test } from '@e2e-dev/web';
import { expect } from 'e2e';

test('x', async ({ app, browser }) => {
  await app.open('/home');
  await app.open(String.fromCharCode(104, 116, 116, 112, 115, 58, 47, 47, 101, 46, 120));
});
