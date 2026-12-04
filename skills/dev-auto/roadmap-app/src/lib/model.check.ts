// Self-check for the model: node src/lib/model.check.ts
import assert from 'node:assert/strict'
import { build, people, STAGES, type Issue } from './model.ts'

const I = (n: number, o: Partial<Issue> = {}): Issue => ({ n, t: `t${n}`, type: 'Task', open: true, done: false, ms: 'Staging cut', later: false, parent: 1, kids: 0, kidsDone: 0, blockers: [], deps: [], who: null, updated: '2026-11-22T00:00:00Z', status: 'Todo', agent: null, area: null, ...o })
const m = build({ areas: [], milestones: ['Staging cut', 'Mac sign-off'], pipeline: { devPrs: [{ n: 9, t: 'pr', head: 'h', auto: false, draft: false, checks: 'green', issues: [3], updated: '' }] }, issues: [
  I(1, { type: 'Feature', parent: null, kids: 4, kidsDone: 1 }),
  I(2, { open: false, done: true }),
  I(3, { status: 'In Progress', agent: 'Reviewing', deps: [2], now: {
    stage: 0, checkpoints: ['active', 'pending', 'pending', 'pending'],
    status: 'Coding', warning: false, who: [], pr: null,
  } }),
  I(4, { blockers: [3], deps: [3], ready: false, holdReason: 'blocked by #3' }),
  I(5, { agent: 'Needs you', ms: null, holdReason: 'needs operator' }),
  I(6, { type: 'Feature', parent: null, ms: 'Mac sign-off', blockers: [4], deps: [4] }),
] })
assert.deepEqual(people('coder gpt-6.2-sol high @a · PR worker claude-sonnet-5-5 medium @b'), [{ role: 'coder', model: 'gpt-6.2-sol high', acct: 'a' }, { role: 'PR worker', model: 'claude-sonnet-5-5 medium', acct: 'b' }])
assert.equal(m.stageOf(m.by.get(3)!), 0, 'a PR and a Project phase are insufficient evidence')
assert.equal(m.kind(m.by.get(4)!), 'blk')
assert.equal(m.msOf(m.by.get(5)!), 'Staging cut', 'milestone falls back to the parent')
const sc = m.milestones[0]
assert.deepEqual([sc.total, sc.done, sc.running, sc.you, sc.blocked, sc.ready], [4, 1, 1, 1, 1, 0])
assert.deepEqual(m.milestones[1].gates.map((g) => g.n), [4], 'a cross-milestone blocker is a gate')
assert.deepEqual([...m.gridRows[0].cells.keys()].sort(), [1, 2, 3], 'wave = 1 + dependency chain')
assert.deepEqual(m.unblocks.get(3)?.map((i) => i.n), [4])
assert.equal(m.featureState(m.by.get(1)!).kind, 'you', 'a feature needs you when a ticket does')
assert.deepEqual(m.featureState(m.by.get(6)!).waits.map((w) => w.n), [4], 'an unticketed feature waits on its own blockers')
assert.equal(m.inFlight.length + m.readyTickets.length + m.blockedTickets.length, m.overall.remaining, 'header counts split the open tickets')

const ready = build({ areas: [], pipeline: {}, issues: [
  I(7, { type: 'Bug', agent: 'Queued', ready: true, holdReason: null }),
  I(8, { ready: false, holdReason: 'no seat' }),
  I(9, { ready: false, holdReason: 'needs operator', kids: 1 }),
  I(10, { type: 'Feature', parent: null }),
] })
assert.deepEqual(ready.readyTickets.map(i => i.n), [7])
assert.deepEqual(ready.blockedTickets.map(i => i.holdReason), ['no seat', 'needs operator'])
assert.deepEqual(ready.inFlight, [])
assert.equal(ready.kind(ready.by.get(8)!), 'blk')
assert.deepEqual(STAGES, ['Code', 'Task CI', 'Review', 'Merge'])
const draft = I(1422, { ms: 'Mac fixes', now: {
  stage: 2, checkpoints: ['done', 'done', 'pending', 'pending'],
  status: 'Waiting for review request', warning: false, who: [],
  pr: { n: 1591, repo: 'hr-relay', t: 'Draft', head: 'task/a/b', auto: false, draft: true,
    checks: 'green', issues: [1422], updated: '' },
} })
const reviewed = I(1425, { ms: 'Staging cut', agent: 'Coding', now: {
  stage: 3, checkpoints: ['done', 'done', 'done', 'active'],
  status: 'Ready to merge', warning: false, who: [], pr: null,
} })
const merging = I(1477, { ms: 'Windows fixes', agent: 'Needs you', now: {
  stage: 3, checkpoints: ['done', 'done', 'done', 'active'],
  status: 'Ready to merge', warning: false, who: [], pr: null,
} })
const finished = I(1500, { ms: 'Mac fixes', open: false, done: true, now: {
  stage: 3, checkpoints: ['done', 'done', 'done', 'done'],
  status: 'Done', warning: false, who: [], pr: null,
} })
const live = (issues: Issue[]) => build({
  areas: [], milestones: ['Later', 'Windows fixes', 'Mac fixes'], issues,
  pipeline: { fullRun: { conclusion: 'failure', status: 'completed', createdAt: '', url: 'https://github.com/example/actions/runs/12' } },
})
const grouped = live([draft, merging, reviewed, finished])
assert.equal(grouped.stageOf(draft), 2)
assert.equal(grouped.stageOf(reviewed), 3)
assert.equal(grouped.needsYou(merging), false)
assert.equal(grouped.kind(merging), 'run')
assert.deepEqual(grouped.workerRows.map(i => i.n), [1425, 1477, 1422])
assert.deepEqual(grouped.ticketSections.map(s => [s.name, s.rows.map(i => i.n), s.open, s.inProgress, s.done]), [
  ['Staging cut', [1425], 1, 1, 0], ['Mac fixes', [1422], 1, 1, 1],
  ['Mac sign-off', [], 0, 0, 0], ['Windows', [1477], 1, 1, 0], ['Later', [], 0, 0, 0],
  ['No milestone', [], 0, 0, 0],
])
assert.deepEqual(live([{ ...draft, ms: 'Later' }, merging, reviewed]).ticketSections[4].rows.map(i => i.n), [1422])
const split = build({ areas: [], milestones: ['A', 'B'], pipeline: {}, issues: [
  I(20, { type: 'Feature', parent: null, ms: 'B', kids: 4, kidsDone: 0 }),
  I(21, { parent: 20, ms: 'A', ready: true }), I(22, { parent: 20, ms: 'B', ready: true }),
  I(23, { parent: 20, ms: 'B', ready: true }), I(24, { parent: 20, ms: 'B', ready: true }),
] })
const slice = (name: string) => split.milestones.find((x) => x.name === name)!.features.map((x) => [x.f.n, x.tickets.filter((t) => t.open).length])
assert.deepEqual([slice('A'), slice('B')], [[[20, 1]], [[20, 3]]], 'a feature row counts only its milestone tickets')
for (const ms of split.milestones) assert.equal(ms.features.reduce((n, x) => n + x.tickets.filter((t) => t.open).length, 0), ms.remaining)
console.log('model ok')
