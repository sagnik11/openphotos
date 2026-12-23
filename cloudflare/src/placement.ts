// Where the containers run (OPENPHOTOS_SERVER_LOCATION; docs/deploy-cloudflare.md, "Where the
// server runs").
//
// Unset, a Durable Object is created near its first request, and Cloudflare starts its container in
// "a suitable location based on request routing, available capacity, and image availability"
// (https://developers.cloudflare.com/containers/concepts/placement/). An object never moves: "Only
// the first call to get() for a particular Object will respect the hint"
// (https://developers.cloudflare.com/durable-objects/reference/data-location/). So another place
// means other objects, under names of their own, and containers.ts has the old ones stop first.
//
// A hint is a wish. What binds a container is the jurisdiction of its object, the only placement
// that Durable Object scheduling knows for containers: "us" keeps them in eastern or western North
// America, "eu" in the European Union. There is none for other regions, where the container may start
// elsewhere. Admin > Storage shows where it did.

export const PLACES = {
  enam: { jurisdiction: 'us' },
  wnam: { jurisdiction: 'us' },
  weur: { jurisdiction: 'eu' },
  eeur: { jurisdiction: 'eu' },
  apac: {},
  'apac-ne': {},
  'apac-se': {},
  oc: {},
} as const satisfies Partial<Record<DurableObjectLocationHint, { jurisdiction?: DurableObjectJurisdiction }>>;

export type NamedPlace = keyof typeof PLACES;
/** `''`: wherever Cloudflare puts it, which is the default. */
export type Place = NamedPlace | '';

/** The one instance of each container class (containers.ts, "Scaling"). */
export const INSTANCE = 'main';

const isNamed = (value: string): value is NamedPlace => Object.hasOwn(PLACES, value);

export function serverPlace(env: { OPENPHOTOS_SERVER_LOCATION?: string }): Place {
  const wanted = env.OPENPHOTOS_SERVER_LOCATION?.trim().toLowerCase() ?? '';
  if (wanted === '' || isNamed(wanted)) return wanted;
  console.error(`OPENPHOTOS_SERVER_LOCATION=${wanted} is not one of ${Object.keys(PLACES).join(', ')}; leaving the place to Cloudflare`);
  return '';
}

/** The place an object was made for, from its name. */
export function placeOf({ name, jurisdiction }: Pick<DurableObjectId, 'name' | 'jurisdiction'>): Place {
  const place = name?.startsWith(`${INSTANCE}-`) ? name.slice(INSTANCE.length + 1) : '';
  if (isNamed(place)) return place;
  // The default object has none. Taken for it, this one would start a second set of containers.
  if (jurisdiction) throw new Error(`an object in the jurisdiction "${jurisdiction}" does not know its place (${name})`);
  return '';
}

/** The object of a container class for a place. The same place always gives the same object. */
export function instanceAt<T extends Rpc.DurableObjectBranded | undefined>(namespace: DurableObjectNamespace<T>, place: Place): DurableObjectStub<T> {
  if (place === '') return namespace.getByName(INSTANCE);
  const wanted: { jurisdiction?: DurableObjectJurisdiction } = PLACES[place];
  const within = wanted.jurisdiction ? namespace.jurisdiction(wanted.jurisdiction) : namespace;
  return within.getByName(`${INSTANCE}-${place}`, { locationHint: place });
}
