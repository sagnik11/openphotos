/** Leaving the app for another address; tests put their own functions here. */
export const browser = {
  go: (url: string) => window.location.assign(url),
  replace: (url: string) => window.location.replace(url),
}
