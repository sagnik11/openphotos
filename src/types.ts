export type View = 'photos' | 'favorites' | 'albums'

export type Photo = {
  id: string
  name: string
  url: string
  createdAt: number
  favorite: boolean
  album: string
}
