/** Labels are looked up as `nav.<id>` in the message catalogue. */
export const navItems = [
  { to: '/', icon: 'photos', id: 'photos', end: true },
  { to: '/favorites', icon: 'heart', id: 'favorites', end: false },
  { to: '/albums', icon: 'album', id: 'albums', end: false },
] as const
