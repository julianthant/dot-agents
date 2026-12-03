import { useEffect, useMemo, useState } from 'react'
import { Counts, FeatureCounts, FeatureList, GridSide, Legend, MilestoneGates, NowTable, Panel, RoadmapGrid, Stamp, StatusBar } from '@/components/roadmap'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { TooltipProvider } from '@/components/ui/tooltip'
import { build, type Model } from '@/lib/model'
import { useRoadmapData } from '@/lib/use-data'

// Now, the grid and the milestone cards at full width; below lg they split into tabs.
function Cockpit({ m }: { m: Model }) {
  const now = (
    <Panel id="h-now" title="Now" meta={`${m.workerRows.length} in flight`} right={m.workerRows.some(m.needsYou) && <span className="inline-flex items-center gap-1.5 text-you"><span className="size-[7px] rounded-full bg-you" />{m.workerRows.filter(m.needsYou).length} waiting for the operator</span>}>
      <NowTable m={m} />
    </Panel>
  )
  const road = <Panel id="h-road" title="Roadmap" meta="select a square for details" right={<Legend />}><div className="grid grid-cols-[minmax(0,1fr)_340px] gap-5 max-xl:grid-cols-1"><RoadmapGrid m={m} large /><GridSide m={m} /></div></Panel>
  const milestones = (
    <section aria-labelledby="h-ms" className="grid gap-3">
      <h2 id="h-ms" className="sr-only">Milestones</h2>
      <ol className="grid grid-cols-4 gap-4 max-xl:grid-cols-2 max-sm:grid-cols-1">
        {m.milestones.map((ms) => (
          <li key={ms.name} className="grid min-w-0 content-start gap-3 rounded-[10px] border bg-card p-4">
            <div className="flex items-baseline gap-2">
              <h3 className="text-[15px] font-bold">{ms.name}</h3>
              <span className="ml-auto text-sm text-muted-foreground"><b className="font-bold text-foreground">{ms.done}</b>/{ms.total} done</span>
            </div>
            <StatusBar t={ms} />
            <div className="grid gap-1.5 border-t pt-3">
              <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 text-[11px] font-medium text-muted-foreground"><span>Features · {ms.features.length}</span><FeatureCounts m={m} feats={ms.features} /></div>
              <FeatureList m={m} feats={ms.features} />
            </div>
            <div className="border-t pt-3"><MilestoneGates m={m} ms={ms} /></div>
          </li>
        ))}
      </ol>
    </section>
  )
  return (
    <>
      <div className="grid min-w-0 gap-4 max-lg:hidden">{now}{road}{milestones}</div>
      <Tabs defaultValue="now" className="hidden gap-4 max-lg:flex">
        <TabsList className="w-full">
          <TabsTrigger value="now">Now</TabsTrigger><TabsTrigger value="milestones">Milestones</TabsTrigger><TabsTrigger value="roadmap">Roadmap</TabsTrigger>
        </TabsList>
        <TabsContent value="now" className="grid gap-4">{now}</TabsContent>
        <TabsContent value="milestones" className="grid gap-4">{milestones}</TabsContent>
        <TabsContent value="roadmap" className="grid gap-4">{road}</TabsContent>
      </Tabs>
    </>
  )
}

export default function App() {
  const feed = useRoadmapData()
  const [, clock] = useState(0)
  useEffect(() => {
    const timer = setInterval(() => clock((tick) => tick + 1), 5_000)
    return () => clearInterval(timer)
  }, [])
  const data = feed.data
  const githubTime = data?.githubFetchedAt
  const age = githubTime ? Math.max(0, (Date.now() - Date.parse(githubTime)) / 1000) : null
  const stale = age === null || age > 60
  const m = useMemo(() => (data ? build(data) : null), [data])
  const githubStatus = data?.githubStatus
  const limitedUntil = Math.max(githubStatus?.limitedUntil ?? 0, githubStatus?.graphql?.limitedUntil ?? 0)
  const sinceFetch = feed.fetchedAt ? (Date.now() - feed.fetchedAt) / 1000 : 0
  const sourceNames: Record<string, string> = {
    'runs:hr-relay': 'HR Relay runs', 'runs:dot-agents': 'dot-agents runs',
    prs: 'PRs', heads: 'Branch heads', issues: 'Issues', project: 'Project', pipeline: 'Release pipeline',
  }

  return (
    <TooltipProvider delayDuration={200}>
      <main className="mx-auto grid max-w-[1440px] grid-cols-[minmax(0,1fr)] gap-4 px-4 pt-6 pb-12 sm:px-6">
        <header className="grid gap-3.5">
          <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-2">
            <h1 className="text-[22px] font-bold tracking-[-0.015em]">hr-relay roadmap</h1>
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <div className="grid gap-0.5">
                <span className={stale ? 'text-xs text-you' : 'text-xs text-muted-foreground'}>
                  {age === null ? 'GitHub data stale · awaiting samples' : `GitHub data ${Math.floor(age)}s old${stale ? ' · stale' : ''}`}
                </span>
                <Stamp feed={feed} />
              </div>
            </div>
          </div>
          {githubStatus?.sources && <ul aria-label="GitHub source ages" className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
            {Object.entries(githubStatus.sources).map(([name, source]) => {
              const seconds = source.ageSeconds === null ? null : Math.floor(source.ageSeconds + sinceFetch)
              const outdated = source.stale || (seconds !== null && seconds > source.maxAgeSeconds)
              return <li key={name} className={outdated ? 'text-you' : undefined}>
                {sourceNames[name] ?? name} · {seconds === null ? 'awaiting sample' : `${seconds}s${outdated ? ' · stale' : ''}`}
              </li>
            })}
          </ul>}
          {limitedUntil * 1000 > Date.now() && <p role="status" className="text-xs text-you">GitHub limit reached, resets <time dateTime={new Date(limitedUntil * 1000).toISOString()}>{new Date(limitedUntil * 1000).toLocaleTimeString()}</time></p>}
          {m && <Counts m={m} />}
        </header>
        {m ? <Cockpit m={m} /> : feed.error
          ? <p role="alert" className="rounded-[10px] border border-blk/50 bg-card p-4 text-sm">Could not load the roadmap. {feed.error}</p>
          : <p className="text-sm text-muted-foreground" role="status">Loading the roadmap…</p>}
        {data?.tick && <section aria-label="Dev-auto tick" className="text-xs text-muted-foreground">
          Last tick <time dateTime={data.tick.lastRun}>{new Date(data.tick.lastRun).toLocaleString()}</time>
          {data.tick.errors.length > 0 && <ul className="text-you">
            {data.tick.errors.map(({ phase, error }, index) => <li key={index}>{phase} · {error}</li>)}
          </ul>}
        </section>}
      </main>
    </TooltipProvider>
  )
}
