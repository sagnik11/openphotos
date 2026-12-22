// Vite's ?raw imports: the file's text (test/settings.test.ts).
declare module '*?raw' {
  const text: string;
  export default text;
}
