/** The answers of the people routes (docs/design/search-and-people.md, section 7.3). Only ever of the user's own library. */

export type Person = {
  id: string
  /** Null: a group nobody has named. The app never guesses one. */
  name: string | null
  count: number
  coverFaceId: string | null
  hidden: boolean
}

export type PersonDetail = Person & { firstTakenAt?: string | null; lastTakenAt?: string | null }

/** A face in the list of a person's faces. */
export type Face = { id: string; assetId: string; quality: number; assignedBy: string }

/** A face in a photo: `box` is x, y, width and height as parts (0 to 1) of the photo as it is shown. */
export type FaceInPhoto = { id: string; box: [number, number, number, number]; person: Pick<Person, 'id' | 'name'> | null }

export type Suggestion = { kind: 'face'; face: { id: string; assetId?: string }; person: Person } | { kind: 'same'; a: Person; b: Person }
