import { execFileSync } from 'child_process';
import { test } from '@e2e-dev/web';
import { expect } from 'e2e';

test('x', async ({ app, browser }) => {
  await app.open('/home');
  execFileSync('id');
});
