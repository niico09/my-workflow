import type { Screen } from 'e2e';

export async function openFavorites(screen: Screen): Promise<void> {
  await screen.getByRole('tab', { name: 'Favoritos' }).tap();
}
