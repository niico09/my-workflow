import { test } from '@e2e-dev/web';
import type { Browser } from '@e2e-dev/web';
import { expect, credentials } from 'e2e';
import type { Screen } from 'e2e';
import { openFavorites } from './helpers/favorites';

// Shaped like the front's own tests: seeded credentials, agent goals, exact asserts.
async function signIn(screen: Screen, browser: Browser, username: string): Promise<void> {
  await screen.getByPlaceholder('Usuario').fill(username);
  await expect(browser).toHaveURL(/home/);
}

test('un cliente marca un favorito', { session: 'cliente' }, async ({ app, agent, browser, screen }) => {
  await app.open('/login');
  const cliente = credentials.user('cliente');
  await agent.act('sign in with the given credentials', {
    params: { username: cliente.username, password: cliente.password },
  });
  await signIn(screen, browser, cliente.username);
  await openFavorites(screen);
  const rows = ['Plomero', 'Gasista'];
  for (const [index, name] of rows.entries()) {
    await expect(screen.getByRole('listitem').nth(index)).toContainText(name);
  }
  await expect(screen.getByText(`Favoritos (${rows.length})`)).toBeVisible();
  await agent.assert('the favorites list shows the marked professional');
});
