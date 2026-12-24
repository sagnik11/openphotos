/** The address of a face's picture: an id and nothing else. */
export const facePicture = (faceId: string) => `/api/faces/${encodeURIComponent(faceId)}/picture`
