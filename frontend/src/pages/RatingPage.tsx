import { useState } from 'react'
import { Link } from 'react-router-dom'
import { ratingApi } from '../api/rating'
import { leaderboardApi } from '../api/leaderboard'
import type { StreakMode } from '../api/leaderboard'
import { useAuth } from '../auth/AuthContext'
import { useAsync } from '../lib/useAsync'
import { fullName, plural } from '../lib/format'
import { FIELD_LABELS } from '../lib/profileFieldLabels'
import { Avatar } from '../components/ui/Avatar'
import { PageLoader } from '../components/ui/Spinner'
import { StatePanel } from '../components/ui/StatePanel'
import { IconTrophy } from '../components/ui/icons'
import type { RatingEntry, RatingGender, RatingPeriod, StatsLockReason } from '../types'

type View = 'rating' | 'streak' | 'km'

const VIEWS: [View, string][] = [
  ['rating', 'Рейтинг'],
  ['streak', 'Серия'],
  ['km', 'По километрам'],
]

const PERIODS: [RatingPeriod, string][] = [
  ['all', 'За всё время'],
  ['year', 'За этот год'],
  ['month', 'За этот месяц'],
]

const GENDERS: [RatingGender, string][] = [
  ['all', 'Все'],
  ['male', 'Мужчины'],
  ['female', 'Женщины'],
]

const VIEW_SUBTITLE: Record<View, string> = {
  rating: 'Рейтинг строится по числу завершённых пробежек (finished), подтверждённых администратором. Чем активнее бежишь — тем выше в таблице.',
  streak: 'Серии подтверждённых полных DX подряд. DNF и пропуск рейтингового события прерывают серию. События без рейтинговых групп не влияют на неё.',
  km: 'Топ по суммарному километражу полных DX.',
}

interface DisplayEntry {
  rank: number
  user_id: number
  first_name: string
  last_name: string
  avatar_url?: string | null
  city?: string | null
  value: number
  valueLabel: string
  secondary?: { value: number; label: string }
}

function formatValue(value: number): string {
  return Number.isInteger(value) ? String(value) : value.toFixed(1).replace('.', ',')
}

export function RatingPage() {
  const { user: authUser } = useAuth()
  const [view, setView] = useState<View>('rating')
  const [period, setPeriod] = useState<RatingPeriod>('all')
  const [streakMode, setStreakMode] = useState<StreakMode>('current')
  const [gender, setGender] = useState<RatingGender>('all')
  const [page, setPage] = useState(1)

  const changeView = (v: View) => {
    setView(v)
    setPage(1)
  }
  const changePeriod = (p: RatingPeriod) => {
    setPeriod(p)
    setPage(1)
  }
  const changeGender = (g: RatingGender) => {
    setGender(g)
    setPage(1)
  }

  const { data, loading, error, reload } = useAsync(async () => {
    if (view === 'rating') {
      const res = await ratingApi.list(period, page, gender)
      const toDisplay = (e: RatingEntry): DisplayEntry => ({
        rank: e.rank,
        user_id: e.user_id,
        first_name: e.first_name,
        last_name: e.last_name,
        avatar_url: e.avatar_url,
        city: e.city,
        value: e.score,
        valueLabel: 'балл',
        secondary: { value: e.finished_count, label: 'финишей' },
      })
      const totalPages = Math.max(1, Math.ceil(res.total / res.pageSize))
      return {
        entries: res.entries.map(toDisplay),
        me: res.me ? toDisplay(res.me) : null,
        lockReason: res.lockReason,
        missingFields: res.missingFields,
        pagination: {
          page: res.page,
          totalPages,
          total: res.total,
          myPage: res.me ? Math.ceil(res.me.rank / res.pageSize) : null,
        },
      }
    }
    // Streak is period-agnostic — always fetched as "all" regardless of the
    // period toggle (which is hidden for this view anyway).
    const { entries, me, lockReason, missingFields } = await leaderboardApi.list(
      view,
      view === 'streak' ? 'all' : period,
      gender,
      streakMode,
    )
    const toDisplay = (e: (typeof entries)[number]): DisplayEntry => ({
      rank: e.rank,
      user_id: e.user_id,
      first_name: e.first_name,
      last_name: e.last_name,
      avatar_url: e.avatar_url,
      value: e.value,
      valueLabel: view === 'streak' ? 'DX подряд' : 'км',
    })
    return {
      entries: entries.map(toDisplay),
      me: me ? toDisplay(me) : null,
      lockReason,
      missingFields,
      pagination: null,
    }
  }, [view, period, gender, page, streakMode])

  const entries = data?.entries ?? []
  const meEntry = data?.me ?? null
  const pagination = data?.pagination ?? null
  // The podium (top 3) only makes sense on the first page of the full ranking;
  // deeper pages are a plain ranked list.
  const showPodium = !pagination || pagination.page === 1
  const podium = showPodium ? entries.slice(0, 3) : []
  const rest = showPodium ? entries.slice(3) : entries
  const hasSecondary = entries.some((e) => e.secondary)

  return (
    <div>
      <header className="relative overflow-hidden bg-ink text-paper">
        <div
          className="pointer-events-none absolute inset-0 opacity-70"
          style={{
            backgroundImage:
              'radial-gradient(50% 80% at 85% 0%, rgba(255,255,255,0.14), transparent 60%), radial-gradient(50% 70% at 10% 100%, rgba(255,255,255,0.08), transparent 60%)',
          }}
        />
        <div className="stripe absolute inset-x-0 top-0 h-1.5" />
        <div className="container-page relative py-14 sm:py-16">
          <div className="flex flex-wrap items-center gap-2.5">
            <span className="eyebrow text-volt">
              <IconTrophy width={16} height={16} /> Лидерборд
            </span>
            <span className="chip border border-paper/15 bg-paper/[0.06] text-paper/60">
              {view === 'rating'
                ? pagination
                  ? `${pagination.total} ${plural(pagination.total, 'участник', 'участника', 'участников')}`
                  : 'Все участники'
                : 'Топ-20'}
            </span>
          </div>
          <h1 className="mt-3 font-display text-4xl leading-tight sm:text-5xl">
            Рейтинг сообщества
          </h1>
          <p className="mt-3 max-w-xl text-paper/65">{VIEW_SUBTITLE[view]}</p>

          <div className="mt-7 flex flex-wrap gap-3">
            <div className="inline-flex rounded-full border border-paper/15 bg-paper/[0.06] p-1 text-sm font-semibold">
              {VIEWS.map(([key, label]) => (
                <button
                  key={key}
                  onClick={() => changeView(key)}
                  className={`rounded-full px-4 py-1.5 transition ${
                    view === key ? 'bg-volt text-ink' : 'text-paper/70 hover:text-paper'
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>
            {view !== 'streak' && (
              <div className="inline-flex rounded-full border border-paper/15 bg-paper/[0.06] p-1 text-sm font-semibold">
                {PERIODS.map(([key, label]) => (
                  <button
                    key={key}
                    onClick={() => changePeriod(key)}
                    className={`rounded-full px-4 py-1.5 transition ${
                      period === key ? 'bg-volt text-ink' : 'text-paper/70 hover:text-paper'
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>
            )}
            {view === 'streak' && <div className="inline-flex rounded-full border border-paper/15 bg-paper/[0.06] p-1 text-sm font-semibold">
              {([['current', 'Текущая серия'], ['longest', 'Максимальная серия']] as const).map(([key, label]) => (
                <button key={key} onClick={() => setStreakMode(key)} aria-pressed={streakMode === key}
                  className={`rounded-full px-4 py-1.5 transition ${streakMode === key ? 'bg-volt text-ink' : 'text-paper/70 hover:text-paper'}`}>
                  {label}
                </button>
              ))}
            </div>}
            <div className="inline-flex rounded-full border border-paper/15 bg-paper/[0.06] p-1 text-sm font-semibold">
              {GENDERS.map(([key, label]) => (
                <button
                  key={key}
                  onClick={() => changeGender(key)}
                  className={`rounded-full px-4 py-1.5 transition ${
                    gender === key ? 'bg-volt text-ink' : 'text-paper/70 hover:text-paper'
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>
        </div>
      </header>

      <section className="container-page py-12 sm:py-16">
        {loading ? (
          <PageLoader />
        ) : error ? (
          <StatePanel
            tone="error"
            title="Не удалось загрузить рейтинг"
            description={error}
            action={
              <button onClick={reload} className="btn-ink">
                Повторить
              </button>
            }
          />
        ) : data?.lockReason ? (
          <LockedStats lockReason={data.lockReason} missingFields={data.missingFields} />
        ) : entries.length === 0 ? (
          <StatePanel
            title="Пока пусто"
            description="Как только появятся подтверждённые результаты, здесь выстроится таблица лидеров."
            icon={<IconTrophy />}
          />
        ) : (
          <>
            {podium.length > 0 && <Podium entries={podium} myId={authUser?.id} />}

            {rest.length > 0 && (
              <div className="mt-10 overflow-hidden rounded-xl2 border border-ink/[0.08] bg-white shadow-card">
                <div
                  className={`grid grid-cols-[3rem_1fr_auto] gap-3 border-b border-ink/10 bg-paper-soft/60 px-4 py-3 font-mono text-[0.65rem] uppercase tracking-[0.14em] text-ink-600 ${hasSecondary ? 'sm:grid-cols-[3.5rem_1fr_7rem_5rem]' : 'sm:grid-cols-[3.5rem_1fr_5rem]'}`}
                >
                  <span>#</span>
                  <span>Бегун</span>
                  {hasSecondary && <span className="hidden text-right sm:block">Финишей</span>}
                  <span className="text-right">Значение</span>
                </div>
                <ul className="divide-y divide-ink/[0.06]">
                  {rest.map((e) => (
                    <RatingRow key={e.user_id} entry={e} hasSecondary={hasSecondary} isMe={e.user_id === authUser?.id} />
                  ))}
                </ul>
              </div>
            )}

            {meEntry && (
              <div className="mt-4 overflow-hidden rounded-xl2 border border-signal/30 bg-signal-wash shadow-card">
                <div className="flex items-center justify-between gap-2 border-b border-signal/20 px-4 py-2 font-mono text-[0.6rem] uppercase tracking-[0.14em] text-signal-600">
                  <span>Ваш результат</span>
                  {pagination?.myPage && (
                    <button
                      onClick={() => setPage(pagination.myPage!)}
                      className="rounded-full bg-signal px-2 py-0.5 text-white transition hover:opacity-90"
                    >
                      Стр. {pagination.myPage} →
                    </button>
                  )}
                </div>
                <ul>
                  <RatingRow entry={meEntry} hasSecondary={hasSecondary} isMe />
                </ul>
              </div>
            )}

            {pagination && (
              <RatingPager
                page={pagination.page}
                totalPages={pagination.totalPages}
                myPage={pagination.myPage}
                onChange={setPage}
              />
            )}
          </>
        )}
      </section>
    </div>
  )
}

/** Windowed page list: always first + last + a small window around the current
 * page, plus the viewer's own page (so it can be marked), with 'gap' markers
 * standing in for the skipped runs. */
function pageWindow(current: number, total: number, myPage: number | null): (number | 'gap')[] {
  const wanted = new Set<number>([1, total, current, current - 1, current + 1])
  if (myPage) wanted.add(myPage)
  const sorted = [...wanted].filter((p) => p >= 1 && p <= total).sort((a, b) => a - b)
  const out: (number | 'gap')[] = []
  let prev = 0
  for (const p of sorted) {
    if (p - prev > 1) out.push('gap')
    out.push(p)
    prev = p
  }
  return out
}

function RatingPager({
  page,
  totalPages,
  myPage,
  onChange,
}: {
  page: number
  totalPages: number
  myPage: number | null
  onChange: (page: number) => void
}) {
  if (totalPages <= 1) return null
  return (
    <div className="mt-8 flex flex-wrap items-center justify-center gap-1.5">
      <button
        onClick={() => onChange(page - 1)}
        disabled={page <= 1}
        className="btn-ghost btn-sm disabled:pointer-events-none disabled:opacity-40"
        aria-label="Предыдущая страница"
      >
        ←
      </button>
      {pageWindow(page, totalPages, myPage).map((n, i) =>
        n === 'gap' ? (
          <span key={`gap-${i}`} className="px-1 text-clay">
            …
          </span>
        ) : (
          <button
            key={n}
            onClick={() => onChange(n)}
            title={n === myPage ? 'Ваша страница' : undefined}
            className={`relative grid h-9 min-w-9 place-items-center rounded-lg px-2 font-mono text-sm tabular transition ${
              n === page ? 'bg-ink text-paper' : 'text-ink-600 hover:bg-ink/5'
            } ${n === myPage && n !== page ? 'ring-2 ring-signal ring-offset-1' : ''}`}
          >
            {n}
            {n === myPage && (
              <span className="absolute -right-1.5 -top-1.5 rounded-full bg-signal px-1 text-[0.5rem] font-semibold leading-tight text-white">
                Вы
              </span>
            )}
          </button>
        ),
      )}
      <button
        onClick={() => onChange(page + 1)}
        disabled={page >= totalPages}
        className="btn-ghost btn-sm disabled:pointer-events-none disabled:opacity-40"
        aria-label="Следующая страница"
      >
        →
      </button>
    </div>
  )
}

function RatingRow({
  entry: e,
  hasSecondary,
  isMe,
}: {
  entry: DisplayEntry
  hasSecondary: boolean
  isMe: boolean
}) {
  return (
    <li
      className={`grid grid-cols-[3rem_1fr_auto] items-center gap-3 px-4 py-3 transition-colors hover:bg-signal-wash/30 ${hasSecondary ? 'sm:grid-cols-[3.5rem_1fr_7rem_5rem]' : 'sm:grid-cols-[3.5rem_1fr_5rem]'} ${isMe ? 'bg-signal-wash/50' : ''}`}
    >
      <span className="font-display text-lg tabular text-ink-600">{e.rank}</span>
      <Link to={`/users/${e.user_id}`} className="flex min-w-0 items-center gap-3 hover:text-signal">
        <Avatar first={e.first_name} last={e.last_name} src={e.avatar_url} size="sm" zoomable />
        <span className="min-w-0">
          <span className="flex items-center gap-1.5 truncate font-semibold text-ink">
            {fullName(e.first_name, e.last_name)}
            {isMe && (
              <span className="chip shrink-0 bg-signal px-1.5 py-0.5 text-white">
                Вы
              </span>
            )}
          </span>
          {e.city && (
            <span className="block truncate font-mono text-[0.65rem] text-clay">{e.city}</span>
          )}
        </span>
      </Link>
      {hasSecondary && (
        <span className="hidden text-right font-mono text-sm tabular text-ink-600 sm:block">
          {e.secondary?.value ?? '—'}
        </span>
      )}
      <span className="text-right font-display text-lg tabular text-signal">
        {formatValue(e.value)}
      </span>
    </li>
  )
}

function Podium({ entries, myId }: { entries: DisplayEntry[]; myId?: number }) {
  // DOM order stays rank order (1st, 2nd, 3rd) — reads naturally top-to-bottom
  // on mobile (single column) and for screen readers. The "2nd, 1st, 3rd"
  // podium layout is a purely visual rearrangement, applied only at sm: and
  // up via CSS order, so it never affects the underlying document order.
  const order = ['sm:order-2', 'sm:order-1', 'sm:order-3']
  const heights = ['', 'sm:mt-8', 'sm:mt-14']
  // Rank communicated by value, not hue: 1st = ink black, 2nd/3rd = a step lighter each.
  const rings = ['ring-ink', 'ring-[#B4B4AF]', 'ring-[#D6D6D2]']
  const badges = ['bg-ink', 'bg-[#B4B4AF]', 'bg-[#D6D6D2]']
  const badgeText = ['text-paper', 'text-ink', 'text-ink']

  return (
    <div className="grid gap-4 sm:grid-cols-3">
      {entries.map((e, i) => {
        const rank = e.rank
        const isMe = e.user_id === myId
        return (
          <Link
            to={`/users/${e.user_id}`}
            key={e.user_id}
            className={`group relative flex flex-col items-center rounded-xl2 border p-6 text-center shadow-card transition-all hover:-translate-y-1 hover:shadow-lift ${order[i]} ${heights[i]} ${isMe ? 'border-signal bg-signal-wash' : 'border-ink/[0.08] bg-white'}`}
          >
            <span
              className={`absolute -top-3 grid h-8 w-8 place-items-center rounded-full font-display text-sm ${badges[i]} ${badgeText[i]}`}
            >
              {rank}
            </span>
            <Avatar
              first={e.first_name}
              last={e.last_name}
              src={e.avatar_url}
              size="lg"
              className={`ring-2 ${rings[i]}`}
              zoomable
            />
            <h3 className="mt-3 flex min-w-0 items-center gap-1.5 font-display text-lg leading-tight text-ink group-hover:text-signal">
              <span className="min-w-0 truncate">{fullName(e.first_name, e.last_name)}</span>
              {isMe && (
                <span className="chip shrink-0 bg-signal px-1.5 py-0.5 text-white">
                  Вы
                </span>
              )}
            </h3>
            {e.city && <p className="font-mono text-xs text-clay">{e.city}</p>}
            <div className="mt-4 flex items-baseline gap-1">
              <span className="font-display text-3xl tabular text-signal">
                {formatValue(e.value)}
              </span>
              <span className="font-mono text-xs text-clay">{e.valueLabel}</span>
            </div>
            {e.secondary && (
              <span className="mt-1 font-mono text-[0.65rem] uppercase tracking-wide text-ink-600">
                {e.secondary.value} {e.secondary.label}
              </span>
            )}
          </Link>
        )
      })}
    </div>
  )
}

function LockedStats({
  lockReason,
  missingFields,
}: {
  lockReason: Exclude<StatsLockReason, null>
  missingFields: string[]
}) {
  return (
    <div className="relative">
      <div aria-hidden className="pointer-events-none select-none blur-sm">
        <div className="grid gap-4 sm:grid-cols-3">
          {[0, 1, 2].map((i) => (
            <div key={i} className="h-48 rounded-xl2 border border-ink/[0.08] bg-white" />
          ))}
        </div>
        <div className="mt-10 space-y-2">
          {Array.from({ length: 6 }).map((_, i) => (
            <div key={i} className="h-14 rounded-xl2 border border-ink/[0.08] bg-white" />
          ))}
        </div>
      </div>
      <div className="absolute inset-0 flex items-center justify-center p-6">
        <div className="max-w-sm rounded-xl2 border border-ink/10 bg-white/95 p-6 text-center shadow-lift backdrop-blur">
          <IconTrophy className="mx-auto text-signal" width={28} height={28} />
          {lockReason === 'anonymous' ? (
            <>
              <h3 className="mt-3 font-display text-lg text-ink">Рейтинг — только для сообщества</h3>
              <p className="mt-2 text-sm text-ink-600">
                Зарегистрируйтесь и заполните профиль на 100%, чтобы увидеть рейтинг и статистику
                участников.
              </p>
              <div className="mt-4 flex flex-wrap justify-center gap-2">
                <Link to="/register" className="btn-primary btn-sm">
                  Зарегистрироваться
                </Link>
                <Link to="/login" className="btn-ghost btn-sm">
                  Войти
                </Link>
              </div>
            </>
          ) : lockReason === 'survey_required' ? (
            <>
              <h3 className="mt-3 font-display text-lg text-ink">Ещё один шаг</h3>
              <p className="mt-2 text-sm text-ink-600">
                Традиционный опрос для всех, кто впервые пришёл на DX в Чебоксарах. Необходимо
                ответить на все вопросы.
              </p>
              <p className="mt-2 text-sm text-ink-600">
                Ответы видит только организатор — заполните анкету, чтобы открыть рейтинг и
                статистику сообщества.
              </p>
              <Link to="/survey?from=/rating" className="btn-primary btn-sm mt-4 inline-flex">
                К анкете
              </Link>
            </>
          ) : lockReason === 'profile_pending_review' ? (
            <>
              <h3 className="mt-3 font-display text-lg text-ink">Анкета на проверке</h3>
              <p className="mt-2 text-sm text-ink-600">
                Данные профиля ожидают подтверждения администратором — рейтинг и статистика
                откроются сразу после проверки.
              </p>
              <Link to="/profile" className="btn-primary btn-sm mt-4 inline-flex">
                В профиль
              </Link>
            </>
          ) : (
            <>
              <h3 className="mt-3 font-display text-lg text-ink">Заполните профиль на 100%</h3>
              <p className="mt-2 text-sm text-ink-600">
                {missingFields.length > 0 ? (
                  <>
                    Осталось:{' '}
                    <span className="font-semibold text-signal-600">
                      {missingFields.map((f) => FIELD_LABELS[f] ?? f).join(', ')}
                    </span>
                    .
                  </>
                ) : (
                  'Загляните в профиль, чтобы завершить заполнение.'
                )}
              </p>
              <Link to="/profile" className="btn-primary btn-sm mt-4 inline-flex">
                Заполнить профиль
              </Link>
            </>
          )}
        </div>
      </div>
    </div>
  )
}
