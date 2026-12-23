import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { Photo, ServerMedia } from '../types'
import { VideoView } from './VideoView'

/** Stored without a proxy: `video` is the original (same `v=`). */
const media = (over: Partial<ServerMedia>): ServerMedia =>
  ({
    kind: 'video',
    status: 'unsupported',
    error: 'format',
    videoStatus: 'ready',
    videoUrl: '/api/assets/a/video?v=1',
    originalUrl: '/api/assets/a/original?v=1',
    placeholder: null,
    posterUrl: null,
    previewUrl: null,
    ownerName: null,
    ...over,
  }) as ServerMedia

const photo = { id: 'a', name: 'A001_C001' } as Photo
const show = (over: Partial<ServerMedia> = {}) => render(<VideoView photo={photo} media={media(over)} videoRef={null} />).container

describe('VideoView', () => {
  it('says that there is no preview of a format nothing can open, and does not try to play it', () => {
    expect(show().querySelector('video')).toBeNull()
    expect(screen.getByRole('status')).toHaveTextContent('There is no preview of this file. You can download the original.')
    expect(document.querySelector('.spinner')).toBeNull()
  })

  it('still plays the original of a video that was only too large to convert', () => {
    expect(show({ error: 'too_large' }).querySelector('video')).toHaveAttribute('src', '/api/assets/a/video?v=1')
  })
})
