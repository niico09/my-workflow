import type { Socket } from 'net';
import { test } from '@e2e-dev/web';
import { expect } from 'e2e';

test('x', async ({ app, browser }) => {
  await app.open('/home');
  const s: Socket | null = null;
  expect(s).toBeNull();
});
