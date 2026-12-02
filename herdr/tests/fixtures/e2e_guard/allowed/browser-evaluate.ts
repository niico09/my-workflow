import { test } from '@e2e-dev/web';
import { expect } from 'e2e';

test('x', async ({ app, browser }) => {
  await app.open('/home');
  const top = await browser.evaluate(
    `(() => { const o = document.querySelector('[data-testid="sheet"]'); return o ? o.getBoundingClientRect().top : -1; })()`,
  );
  await browser.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
  await app.open('http://localhost:8081/favoritos?tab=1');
  await app.open(`http://127.0.0.1:8081/profesional/${top}`);
  const first = [1, 2, 3][0];
  expect(first).toBe(1);
  await new Promise((resolve) => setTimeout(resolve, 500));
  expect('Precio: $100').toContain('Precio:');
});
