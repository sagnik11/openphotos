import { Link } from 'react-router'
import { Icon } from './Icon'

export function NotFound() {
  return (
    <section className="content">
      <div className="empty">
        <Icon name="search" />
        <h1>Page not found</h1>
        <p>There is nothing at this address. It may have been moved, or the link may be mistyped.</p>
        <Link to="/">Go to Photos</Link>
      </div>
    </section>
  )
}
