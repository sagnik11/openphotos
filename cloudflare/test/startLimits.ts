// What Cloudflare checks when ctx.container.start() is called: it throws at once for options outside
// these limits, so the container never starts (Durable Object Container API, "Exceptions";
// Containers limits). The local runtime has no containers, so the tests check them here.

const INSTANCE_TYPES = ['lite', 'basic', 'standard-1', 'standard-2', 'standard-3', 'standard-4'];
const bytes = (text: string) => new TextEncoder().encode(text).byteLength;

/** Throws where the platform's start() would throw or the container could not start. */
export function assertStartable(options: ContainerStartupOptions | undefined): void {
  if (!options?.image) throw new TypeError('image is required');
  if (typeof options.instance === 'string' && !INSTANCE_TYPES.includes(options.instance)) {
    throw new TypeError(`unknown instance type ${options.instance}`);
  }
  const labels = Object.entries(options.labels ?? {});
  if (labels.length > 10) throw new Error('more than 10 labels');
  for (const [name, value] of labels) {
    if (bytes(name) < 1 || bytes(name) > 16) throw new Error(`label name "${name}" must be 1 to 16 bytes`);
    if (bytes(value) > 64) throw new Error(`value of label "${name}" is over 64 bytes`);
  }
  let total = 0;
  for (const [name, value] of Object.entries(options.env ?? {})) {
    if (name.includes('=') || name.includes('\0') || value.includes('\0')) throw new Error(`invalid variable ${name}`);
    if (bytes(name) + bytes(value) > 16_000) throw new Error(`variable ${name} is over 16,000 bytes`);
    total += bytes(name) + bytes(value);
  }
  if (total > 640_000) throw new Error('environment is over 640,000 bytes');
}
