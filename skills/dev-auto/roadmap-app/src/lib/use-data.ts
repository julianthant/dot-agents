import { useEffect, useState } from 'react'
import type { Data, Issue } from './model'

const URL_ = '/data.json'
const EVERY = 5_000

export type Feed = { data: Data | null; error: string | null; fetchedAt: number | null }

function patchRows(before: Issue[] | undefined, incoming: Issue[]): Issue[] {
  if (!before) return incoming
  const byNumber = new Map(before.map((row) => [row.n, row]))
  const rows = incoming.map((row) => {
    const existing = byNumber.get(row.n)
    return existing && JSON.stringify(existing) === JSON.stringify(row) ? existing : row
  })
  return rows.length === before.length && rows.every((row, index) => row === before[index]) ? before : rows
}

export function useRoadmapData(): Feed {
  const [feed, setFeed] = useState<Feed>({ data: null, error: null, fetchedAt: null })
  useEffect(() => {
    let pending: AbortController | undefined
    let polling: number | undefined
    let stream: EventSource
    const show = (data: Data) => {
      if (!Array.isArray(data?.issues)) throw new Error('Roadmap data has no issues list')
      const fetchedAt = Date.now()
      setFeed((last) => ({
        data: {
          ...data,
          issues: patchRows(last.data?.issues, data.issues),
          agentIssues: data.agentIssues && patchRows(last.data?.agentIssues, data.agentIssues),
        },
        error: null,
        fetchedAt,
      }))
    }
    const load = async () => {
      pending?.abort()
      const controller = new AbortController()
      pending = controller
      try {
        const r = await fetch(URL_, { cache: 'no-store', signal: controller.signal })
        if (!r.ok) throw new Error(`data.json answered ${r.status}`)
        const data = (await r.json()) as Data
        if (!controller.signal.aborted) show(data)
      } catch (e) {
        if (!controller.signal.aborted) setFeed((f) => ({ ...f, error: e instanceof Error ? e.message : String(e) }))
      }
    }
    const startPolling = () => {
      if (polling !== undefined) return
      polling = window.setInterval(() => {
        // A terminal HTTP error closes EventSource without scheduling its own retry.
        if (stream.readyState === EventSource.CLOSED) connect()
        void load()
      }, EVERY)
      void load()
    }
    const stopPolling = () => {
      window.clearInterval(polling)
      polling = undefined
      pending?.abort()
    }
    const connect = () => {
      stream = new EventSource('/events')
      stream.onmessage = (event: MessageEvent<string>) => {
        try {
          show(JSON.parse(event.data) as Data)
          stopPolling()
        } catch {
          startPolling()
        }
      }
      stream.onerror = startPolling
    }
    connect()
    return () => {
      stream.close()
      stopPolling()
    }
  }, [])
  return feed
}
