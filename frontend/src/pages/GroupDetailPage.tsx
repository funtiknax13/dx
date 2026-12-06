import { Suspense, lazy, useCallback, useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { groupsApi } from '../api/groups'
import { signupsApi } from '../api/signups'
import { ApiError } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { useAsync } from '../lib/useAsync'
import { formatDistance, formatTime, paceRange, plural, segmentPace } from '../lib/format'
import { PaceSegments } from '../components/ui/PaceSegments'
import { ProtocolTable } from '../components/ProtocolTable'
import { ElevationProfile } from '../components/ElevationProfile'
import { yandexMapsUrl } from '../lib/maps'
import { Avatar } from '../components/ui/Avatar'
import { PageLoader } from '../components/ui/Spinner'
import { StatePanel } from '../components/ui/StatePanel'
import { Spinner } from '../components/ui/Spinner'
import {
  IconArrow,
  IconCheck,
  IconClock,
  IconDownload,
  IconFlag,
  IconMountain,
  IconPin,
  IconRoute,
} from '../components/ui/icons'
import type {
  Group,
  GroupParticipation,
  GroupSignupState,
  Protocol,
  RouteMap as RouteMapData,
  SignupRoster,
} from '../types'

// Lazy — MapLibre GL is heavy, so it only downloads when a map is actually shown.
const RouteMap = lazy(() => import('../components/RouteMap').then((m) => ({ default: m.RouteMap })))
const LocationMap = lazy(() =>
  import('../components/LocationMap').then((m) => ({ default: m.LocationMap })),
)

export function GroupDetailPage() {
  const { id } = useParams<{ id: string }>()
  const { isAuthenticated } = useAuth()

  const { data, loading, error, reload } = useAsync<{
    group: Group
    protocol: Protocol | null
    route: RouteMapData | null
    roster: SignupRoster | null
  }>(async () => {
    const [group, protocol, route, roster] = await Promise.all([
      groupsApi.detail(id!),
      groupsApi.protocol(id!).catch(() => null),
      groupsApi.routeMap(id!).catch(() => null),
      groupsApi.signupRoster(id!).catch(() => null),
    ])
    return { group, protocol, route, roster }
  }, [id])

  if (loading) return <PageLoader />
  if (error || !data) {
    return (
      <div className="container-page py-16">
        <StatePanel
          tone="error"
          title="Группа не найдена"
          description={error ?? 'Проверьте ссылку.'}
          action={
            <Link to="/events" className="btn-ink">
              К событиям
            </Link>
          }
        />
      </div>
    )
  }

  const { group, protocol, route, roster } = data
  const segs = group.pace_segments ?? null
  const simplePace = segs && segs.length === 1 && segs[0].distance_km == null ? segmentPace(segs[0]) : null
  const showSegments = Boolean(segs && segs.length > 0 && !simplePace)
  const pace = simplePace ?? (segs && segs.length ? null : paceRange(group.pace_min, group.pace_max))
  const hasRoute = Boolean(route && route.points.length)
  // The roster is who *plans* to come — once the group has started, the
  // protocol (who actually ran) is what matters, so the intent list is
  // hidden rather than shown as stale/redundant information. `has_started`
  // is computed server-side in Cheboksary time from the group's start time.
  const isUpcoming = !group.has_started

  return (
    <div>
      {/* Header */}
      <header className="border-b border-ink/10 bg-paper-soft/50">
        <div className="container-page py-10 sm:py-12">
          <Link
            to={`/events/${group.event_id}`}
            className="inline-flex items-center gap-2 font-mono text-xs uppercase tracking-[0.2em] text-ink-600 hover:text-signal"
          >
            <IconArrow width={14} height={14} className="rotate-180" /> К событию
          </Link>

          <div className="mt-5 flex flex-col gap-6 lg:flex-row lg:items-end lg:justify-between">
            <div className="flex items-start gap-4">
              {group.distance_code && (
                <span className="grid h-16 w-16 shrink-0 place-items-center rounded-2xl bg-ink font-display text-2xl text-volt">
                  {group.distance_code}
                </span>
              )}
              <div>
                <h1 className="font-display text-3xl leading-tight sm:text-4xl">{group.name}</h1>
                <div className="mt-3 flex flex-wrap items-center gap-x-5 gap-y-2 text-sm text-ink-600">
                  {group.location && (
                    <span className="inline-flex items-center gap-1.5">
                      <IconPin width={16} height={16} className="text-signal" />
                      {group.location}
                    </span>
                  )}
                  {pace && (
                    <span className="inline-flex items-center gap-1.5 font-mono tabular">
                      <IconRoute width={16} height={16} className="text-signal" />
                      {pace} мин/км
                    </span>
                  )}
                  {group.target_distance_km != null && (
                    <span className="inline-flex items-center gap-1.5 font-mono tabular">
                      <IconFlag width={16} height={16} className="text-signal" />
                      {formatDistance(group.target_distance_km)}
                    </span>
                  )}
                  {group.start_time && (
                    <span className="inline-flex items-center gap-1.5 font-mono tabular">
                      <IconClock width={16} height={16} className="text-signal" />
                      старт {formatTime(group.start_time)}
                    </span>
                  )}
                  {group.elevation_difference_m != null && (
                    <span className="inline-flex items-center gap-1.5">
                      <IconMountain width={16} height={16} className="text-signal" />
                      Перепад высоты: {group.elevation_difference_m.toLocaleString('ru-RU')} м
                    </span>
                  )}
                </div>
                {showSegments && segs && (
                  <div className="mt-3 flex items-start gap-2">
                    <IconRoute width={16} height={16} className="mt-0.5 shrink-0 text-signal" />
                    <PaceSegments segments={segs} size="md" className="min-w-0 flex-1" />
                  </div>
                )}
              </div>
            </div>

            {/* Signup is intent to run — only until the group starts. After
                that the same slot becomes "Я бегал(а)": a link into the
                profile's result-entry section (the one place results are
                entered), so a runner who forgot to sign up isn't stuck. */}
            {isUpcoming ? (
              <SignupControl groupId={group.id} authenticated={isAuthenticated} onChange={reload} />
            ) : (
              <ParticipationControl groupId={group.id} authenticated={isAuthenticated} />
            )}
          </div>
        </div>
      </header>

      <div className="container-page grid gap-10 py-12 lg:grid-cols-[1fr_minmax(320px,380px)]">
        {/* Protocol — primary. min-w-0 so the horizontally-scrollable protocol
            table (min-w-[420px]) scrolls inside its box instead of pushing the
            shared mobile grid column past the viewport. */}
        <section className="order-2 min-w-0 lg:order-1">
          <div className="mb-5 flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
            <h2 className="font-display text-2xl sm:text-3xl">Протокол забега</h2>
            {protocol && (
              <span className="font-mono text-xs text-clay">
                {/* Everyone in the protocol who isn't DNF is a finisher — those
                    still without an uploaded time count too (see ProtocolTable). */}
                {protocol.finishers.length + protocol.pending.length}{' '}
                {plural(
                  protocol.finishers.length + protocol.pending.length,
                  'финишёр',
                  'финишёра',
                  'финишёров',
                )}
                {protocol.dnf.length > 0 && ` · ${protocol.dnf.length} DNF`}
              </span>
            )}
          </div>
          {protocol && protocol.group_ids.length > 1 && (
            <p className="mb-4 text-sm text-ink-600">
              Общий протокол на {protocol.group_ids.length} темповые группы этой дистанции.
            </p>
          )}
          {protocol ? (
            <ProtocolTable protocol={protocol} />
          ) : isAuthenticated ? (
            <StatePanel
              title="Протокол недоступен"
              description="Результаты появятся после импорта списка участников администратором."
              icon={<IconFlag />}
            />
          ) : (
            <StatePanel
              title="Протокол — для участников сообщества"
              description="Войдите или зарегистрируйтесь, чтобы увидеть протокол забега."
              icon={<IconFlag />}
              action={
                <div className="flex gap-3">
                  <Link to="/login" state={{ from: `/groups/${group.id}` }} className="btn-primary">
                    Войти
                  </Link>
                  <Link to="/register" className="btn-ghost">
                    Регистрация
                  </Link>
                </div>
              }
            />
          )}
        </section>

        {/* Route sidebar */}
        <aside className="order-1 min-w-0 space-y-5 lg:order-2">
          {isUpcoming && roster && roster.count > 0 && (
            <SignupRosterCard roster={roster} authenticated={isAuthenticated} />
          )}

          {group.start_lat != null && group.start_lng != null && (
            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <h2 className="font-display text-xl">Место старта</h2>
                <a
                  href={yandexMapsUrl(group.start_lat, group.start_lng)}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 text-sm text-ink-600 hover:text-signal"
                >
                  Открыть в картах <IconArrow width={14} height={14} className="-rotate-45" />
                </a>
              </div>
              <Suspense
                fallback={
                  <div className="h-[180px] animate-pulse rounded-xl2 border border-ink/[0.08] bg-ink/5" />
                }
              >
                <LocationMap
                  lat={group.start_lat}
                  lng={group.start_lng}
                  label={group.location ?? undefined}
                  className="h-[180px]"
                />
              </Suspense>
            </div>
          )}

          <div className="flex items-center justify-between">
            <h2 className="font-display text-xl">Маршрут</h2>
            {hasRoute && (
              <a
                href={groupsApi.routeGpxUrl(group.id)}
                className="btn-ink btn-sm"
                download
                target="_blank"
                rel="noreferrer"
              >
                <IconDownload width={16} height={16} /> GPX
              </a>
            )}
          </div>

          {hasRoute && route ? (
            <>
              <Suspense
                fallback={
                  <div className="h-[320px] animate-pulse rounded-xl2 border border-ink/[0.08] bg-ink/5" />
                }
              >
                <RouteMap points={route.points} className="h-[320px]" />
              </Suspense>
              {route.distance_km != null && (
                <div className="grid grid-cols-3 gap-2">
                  <MiniStat label="Дистанция" value={`${route.distance_km.toFixed(1)} км`} />
                  <MiniStat label="Набор" value={`${Math.round(route.ascent_m ?? 0)} м`} />
                  <MiniStat label="Спуск" value={`${Math.round(route.descent_m ?? 0)} м`} />
                </div>
              )}
              {route.elevation?.length > 1 && (
                <ElevationProfile
                  data={route.elevation}
                  ascent={route.ascent_m}
                  descent={route.descent_m}
                />
              )}
            </>
          ) : (
            <div className="rounded-xl2 border border-dashed border-ink/15 bg-white/50 px-5 py-10 text-center">
              <IconRoute className="mx-auto mb-3 text-clay" width={28} height={28} />
              <p className="font-display text-lg text-ink">Маршрут не загружен</p>
              <p className="mt-1 text-sm text-ink-600">
                Организатор ещё не прикрепил GPX-трек к этой группе.
              </p>
            </div>
          )}
        </aside>
      </div>
    </div>
  )
}

function SignupRosterCard({
  roster,
  authenticated,
}: {
  roster: SignupRoster
  authenticated: boolean
}) {
  return (
    <div className="rounded-xl2 border border-ink/[0.08] bg-white p-4 shadow-card">
      <div className="flex items-center justify-between">
        <h2 className="font-display text-xl">Кто идёт</h2>
        <span className="font-mono text-xs text-clay">
          {roster.count} {plural(roster.count, 'человек', 'человека', 'человек')}
        </span>
      </div>
      {authenticated ? (
        <ul className="mt-3 flex flex-wrap gap-x-4 gap-y-2">
          {roster.entries.map((entry) => {
            const [first, ...rest] = entry.display_name.split(' ')
            return (
              <li key={entry.signup_id} className="flex items-center gap-2">
                <Avatar first={first} last={rest.join(' ')} src={entry.avatar_url} size="sm" zoomable />
                <span className="text-sm text-ink-700">{entry.display_name}</span>
              </li>
            )
          })}
        </ul>
      ) : (
        <p className="mt-3 text-sm text-ink-600">
          Список участников виден зарегистрированным пользователям —{' '}
          <Link to="/login" state={{ from: `/groups/${roster.group_id}` }} className="underline">
            войдите
          </Link>
          , чтобы увидеть, кто идёт.
        </p>
      )}
    </div>
  )
}

function MiniStat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-xl border border-ink/[0.08] bg-white p-3 text-center shadow-card">
      <div className="font-display text-lg tabular text-ink">{value}</div>
      <div className="mt-0.5 font-mono text-[0.6rem] uppercase tracking-[0.12em] text-clay">
        {label}
      </div>
    </div>
  )
}

function SignupControl({
  groupId,
  authenticated,
  onChange,
}: {
  groupId: number
  authenticated: boolean
  onChange: () => void
}) {
  const navigate = useNavigate()
  const [state, setState] = useState<GroupSignupState | null>(null)
  const [loading, setLoading] = useState(authenticated)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<string | null>(null)

  const load = useCallback(async () => {
    if (!authenticated) {
      setLoading(false)
      return
    }
    setLoading(true)
    try {
      const s = await groupsApi.signupState(groupId)
      setState(s)
    } catch {
      setState({ signed_up: false })
    } finally {
      setLoading(false)
    }
  }, [authenticated, groupId])

  useEffect(() => {
    void load()
  }, [load])

  if (!authenticated) {
    return (
      <div className="shrink-0">
        <button onClick={() => navigate('/login')} className="btn-primary btn-lg w-full sm:w-auto">
          Войдите, чтобы записаться
        </button>
      </div>
    )
  }

  if (loading) {
    return (
      <div className="btn-ghost btn-lg pointer-events-none w-full justify-center sm:w-auto">
        <Spinner className="h-5 w-5" />
      </div>
    )
  }

  const signedUp = state?.signed_up
  const otherGroup = state?.other_group

  const toggle = async () => {
    setBusy(true)
    setMsg(null)
    try {
      if (signedUp && state?.signup_id) {
        await signupsApi.remove(state.signup_id)
        setState({ signed_up: false })
      } else {
        // Also covers "switch": signing up while already signed up for a
        // different group of this event moves the existing signup here.
        const created = await signupsApi.create(groupId)
        setState({ signed_up: true, signup_id: created.id })
      }
      onChange()
    } catch (e) {
      setMsg(e instanceof ApiError ? e.message : 'Не удалось обновить запись')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="shrink-0 text-right">
      {otherGroup && !signedUp && (
        <p className="mb-2 text-sm text-ink-600">
          Вы записаны в «{otherGroup.group_name}» этого события
        </p>
      )}
      <button
        onClick={toggle}
        disabled={busy}
        className={`btn-lg w-full justify-center sm:w-auto ${signedUp ? 'btn-ghost' : 'btn-primary'}`}
      >
        {busy ? (
          <Spinner className="h-5 w-5" />
        ) : signedUp ? (
          <>
            <IconCheck width={18} height={18} /> Вы записаны · отменить
          </>
        ) : otherGroup ? (
          <>Записаться сюда вместо</>
        ) : (
          <>Записаться в группу</>
        )}
      </button>
      {msg && <p className="mt-2 text-right text-xs text-danger-600">{msg}</p>}
    </div>
  )
}

function ParticipationControl({
  groupId,
  authenticated,
}: {
  groupId: number
  authenticated: boolean
}) {
  const { user } = useAuth()
  const [state, setState] = useState<GroupParticipation | null>(null)
  const [loading, setLoading] = useState(authenticated)

  useEffect(() => {
    if (!authenticated) {
      setLoading(false)
      return
    }
    let active = true
    setLoading(true)
    groupsApi
      .participation(groupId)
      .then((s) => active && setState(s))
      .catch(() => active && setState(null))
      .finally(() => active && setLoading(false))
    return () => {
      active = false
    }
  }, [authenticated, groupId])

  if (!authenticated) {
    return (
      <div className="shrink-0">
        <Link to="/login" className="btn-primary btn-lg w-full justify-center sm:w-auto">
          Войдите, чтобы добавить результат
        </Link>
      </div>
    )
  }
  if (loading) {
    return (
      <div className="btn-ghost btn-lg pointer-events-none w-full justify-center sm:w-auto">
        <Spinner className="h-5 w-5" />
      </div>
    )
  }
  if (!state) return null

  const enter = `/profile?add_result=${groupId}`
  const ranLabel =
    user?.gender === 'female' ? 'Я бегала' : user?.gender === 'male' ? 'Я бегал' : 'Я бегал(а)'

  return (
    <div className="shrink-0 text-right">
      {state.status === 'none' && (
        <Link to={enter} className="btn-primary btn-lg w-full justify-center sm:w-auto">
          {ranLabel}
        </Link>
      )}
      {state.status === 'in_protocol' && (
        <Link to={enter} className="btn-primary btn-lg w-full justify-center sm:w-auto">
          Добавить результат
        </Link>
      )}
      {state.status === 'rejected' && (
        <Link to={enter} className="btn-primary btn-lg w-full justify-center sm:w-auto">
          Загрузить результат заново
        </Link>
      )}
      {state.status === 'pending' && (
        <span className="chip inline-flex bg-ink/10 text-ink-600">Ваш результат на проверке</span>
      )}
      {state.status === 'approved' && (
        <span className="chip inline-flex bg-volt/25 text-ink">
          <IconCheck width={14} height={14} /> Ваш результат подтверждён
        </span>
      )}
      {state.status === 'other_group' && (
        <p className="max-w-xs text-sm text-ink-600">
          В этом событии у вас уже есть результат в группе «{state.other_group_name}»
        </p>
      )}
    </div>
  )
}
