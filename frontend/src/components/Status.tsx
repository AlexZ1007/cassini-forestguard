import type { UseQueryResult } from '@tanstack/react-query'
import type { ReactNode } from 'react'

export function Loading({ what }: { what: string }) {
  return <p className="status">Loading {what}…</p>
}

export function ErrorBox({ error, onRetry }: { error: Error; onRetry?: () => void }) {
  return (
    <div className="status error" role="alert">
      <strong>{error.message}</strong>
      {onRetry && (
        <button type="button" onClick={onRetry}>
          Retry
        </button>
      )}
    </div>
  )
}

/** Renders loading / error states, or `children(data)` once the query has data. */
export function QueryGate<T>({
  query,
  what,
  children,
}: {
  query: UseQueryResult<T, Error>
  what: string
  children: (data: T) => ReactNode
}) {
  if (query.isPending) return <Loading what={what} />
  if (query.isError) return <ErrorBox error={query.error} onRetry={() => void query.refetch()} />
  return <>{children(query.data)}</>
}
