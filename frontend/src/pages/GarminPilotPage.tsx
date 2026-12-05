import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import { garminApi, type GarminActivity } from '../api/garmin'
import { useAuth } from '../auth/AuthContext'
import { Field, PasswordField } from '../components/ui/Field'
import { Modal } from '../components/ui/Modal'
import { PageLoader, Spinner } from '../components/ui/Spinner'
import { StatePanel } from '../components/ui/StatePanel'
import { formatDate, formatDistance, formatDuration, formatTime } from '../lib/format'
import { useAsync } from '../lib/useAsync'

async function dashboard() {
  const [status, activities] = await Promise.all([garminApi.status(), garminApi.activities()])
  return { status, activities }
}

const garminDate = (iso: string | null) => formatDate(iso ?? undefined, {
  day: '2-digit', month: '2-digit', year: 'numeric', timeZone: 'Europe/Moscow',
})

const STATE_LABELS = {
  ready: 'Подходит',
  imported: 'В протоколе',
  occupied: 'Результат уже есть',
  ambiguous: 'Нужна проверка',
  unmatched: 'Не привязана',
}

export function GarminPilotPage() {
  const { user } = useAuth()
  const state = useAsync(async () => {
    const invite = new URLSearchParams(window.location.hash.slice(1)).get('invite')
    if (invite) {
      await garminApi.access(invite)
      window.history.replaceState(null, '', window.location.pathname + window.location.search)
    }
    return dashboard()
  }, [user?.id])
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState(false)
  const inFlight = useRef(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [chosen, setChosen] = useState<GarminActivity | null>(null)

  useEffect(() => {
    const meta = document.createElement('meta')
    meta.name = 'robots'
    meta.content = 'noindex, nofollow'
    document.head.appendChild(meta)
    return () => meta.remove()
  }, [])

  async function perform(action: () => Promise<unknown>, message: string) {
    if (inFlight.current) return
    inFlight.current = true
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      await action()
      setChosen(null)
      state.setData(await dashboard())
      setNotice(message)
    } catch (err) {
      setChosen(null)
      setError(err instanceof Error ? err.message : 'Не удалось выполнить действие')
      try { state.setData(await dashboard()) } catch { /* retain the last successful view */ }
    } finally {
      inFlight.current = false
      setBusy(false)
    }
  }

  const connect = (event: FormEvent) => {
    event.preventDefault()
    const value = password
    setPassword('')
    void perform(() => garminApi.connect(email.trim(), value), 'Ответ Garmin получен.')
  }

  const mfa = (event: FormEvent) => {
    event.preventDefault()
    const value = code.trim()
    setCode('')
    void perform(() => garminApi.mfa(value), 'Подключение подтверждено.')
  }

  if (state.loading) return <PageLoader />
  if (state.error || !state.data) {
    return <div className="container-page py-16">
      <StatePanel title="Закрытый пилот Garmin" tone="error"
        description={state.error ?? 'Не удалось загрузить страницу'}
        action={<button className="btn-ink" onClick={state.reload}>Повторить</button>} />
    </div>
  }

  const { status, activities } = state.data
  return (
    <article>
      <header className="bg-ink text-paper">
        <div className="container-page py-12 sm:py-16">
          <span className="chip bg-volt text-ink">Закрытое тестирование</span>
          <h1 className="mt-4 font-display text-4xl sm:text-5xl">Тренировки Garmin</h1>
          <p className="mt-4 max-w-2xl text-paper/70">
            Подключите Garmin Connect, найдите свою пробежку и привяжите её к протоколу DH.
            Интеграция использует неофициальный API Garmin.
          </p>
        </div>
      </header>
      <div className="container-page space-y-8 py-10 sm:py-14">
        {error && <p role="alert" className="rounded-xl2 border border-danger/30 p-4 text-sm text-danger-600">{error}</p>}
        {notice && <p role="status" className="rounded-xl2 bg-paper-deep p-4 text-sm text-ink">{notice}</p>}
        <section className="rounded-xl2 border border-ink/[0.08] bg-white p-5 shadow-card sm:p-6">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div>
              <h2 className="font-display text-2xl">Подключение</h2>
              <p className="mt-2 text-sm text-clay">
                {status.connected ? status.account_name ?? 'Garmin подключён'
                  : status.mfa_required ? 'Garmin запрашивает код подтверждения' : 'Аккаунт пока не подключён'}
              </p>
            </div>
            {(status.connected || status.mfa_required) && (
              <button type="button" className="btn-ghost btn-sm" disabled={busy}
                onClick={() => void perform(garminApi.disconnect, 'Подключение отключено. Результаты в протоколе сохранены.')}>
                {status.mfa_required ? 'Отменить подключение' : 'Отключить Garmin'}
              </button>
            )}
          </div>
          {status.last_error && !error && <p className="mt-3 text-sm text-danger-600">{status.last_error}</p>}
          {!status.connected && !status.mfa_required && (
            <form onSubmit={connect} className="mt-6 max-w-md space-y-4">
              <Field name="garmin-email" label="Email Garmin Connect" type="email" required
                autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} disabled={busy} />
              <PasswordField name="garmin-password" label="Пароль Garmin Connect" required
                autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} disabled={busy} />
              <p className="text-xs leading-relaxed text-clay">
                DH читает ваши тренировки. Данные в Garmin не изменяются.
                Сохранённая сессия шифруется; при истечении доступа потребуется повторный вход.
              </p>
              <button type="submit" className="btn-ink" disabled={busy}>
                {busy ? <><Spinner /> Подключаем…</> : 'Подключить Garmin'}
              </button>
            </form>
          )}
          {status.mfa_required && (
            <form onSubmit={mfa} className="mt-6 max-w-md space-y-4">
              <Field name="garmin-code" label="Код подтверждения Garmin" required
                autoComplete="one-time-code" value={code} onChange={(e) => setCode(e.target.value)} disabled={busy}
                hint="Введите код, полученный от Garmin. Подтверждение действует 5 минут." />
              <button type="submit" className="btn-ink" disabled={busy}>
                {busy ? <Spinner /> : 'Подтвердить подключение'}
              </button>
            </form>
          )}
          {status.connected && (
            <div className="mt-5 flex flex-wrap items-center gap-4">
              <button type="button" className="btn-ink" disabled={busy}
                onClick={() => void perform(garminApi.sync, 'Список тренировок обновлён.')}>
                {busy ? <Spinner /> : 'Синхронизировать'}
              </button>
              <p className="text-xs text-clay">{status.last_sync_at
                ? `Обновлено: ${garminDate(status.last_sync_at)}, ${formatTime(status.last_sync_at)} МСК`
                : 'Синхронизация ещё не выполнялась'}</p>
            </div>
          )}
        </section>

        <section>
          <h2 className="font-display text-2xl">Последние тренировки</h2>
          <p className="mt-2 mb-6 max-w-3xl text-sm leading-relaxed text-clay">
            Загружаем до 30 последних тренировок по кнопке. Для привязки нужны совпадение старта
            и дистанции, а также ваше участие в загруженном организатором протоколе.
            Неоднозначные совпадения и замена существующего результата в пилоте недоступны.
          </p>
          {activities.length === 0 ? (
            <StatePanel title="Тренировок пока нет" description={status.connected
              ? 'Нажмите «Синхронизировать», чтобы получить тренировки из Garmin Connect.'
              : 'Подключите Garmin, чтобы начать проверку.'} />
          ) : (
            <div className="grid gap-4 lg:grid-cols-2">
              {activities.map((activity) => (
                <div key={activity.id} className="flex flex-col rounded-xl2 border border-ink/[0.08] bg-white p-5 shadow-card">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <h3 className="min-w-0 break-words font-display text-lg">{activity.name}</h3>
                    <span className={`chip ${activity.state === 'ready' ? 'bg-volt text-ink' : 'bg-ink/5 text-ink-600'}`}>
                      {STATE_LABELS[activity.state]}
                    </span>
                  </div>
                  <p className="mt-2 text-sm text-clay">{garminDate(activity.started_at)} · {formatTime(activity.started_at)} МСК</p>
                  <p className="mt-3 font-mono text-sm tabular">{formatDistance(activity.distance_km)} · {formatDuration(activity.duration_seconds)}</p>
                  {activity.event_title && <p className="mt-3 text-sm text-ink">{activity.event_title} · {activity.group_name}</p>}
                  <p className="mt-2 text-sm text-clay">{activity.reason}</p>
                  <div className="mt-auto flex flex-wrap gap-3 pt-5">
                    {activity.state === 'ready' && status.connected && (
                      <button type="button" className="btn-ink btn-sm" disabled={busy} onClick={() => setChosen(activity)}>
                        Привязать к протоколу
                      </button>
                    )}
                    {activity.group_id && <Link to={`/groups/${activity.group_id}`} className="btn-ghost btn-sm">Открыть группу</Link>}
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>
      </div>
      {chosen && <Modal title="Привязать тренировку?" onClose={() => setChosen(null)} closeDisabled={busy}>
        <p className="break-words text-sm leading-relaxed text-ink-700">
          «{chosen.name}» будет добавлена в протокол «{chosen.event_title}», группа «{chosen.group_name}».
          Данные файла будут проверены перед сохранением.
        </p>
        <div className="mt-5 flex flex-wrap gap-3">
          <button type="button" className="btn-ghost" disabled={busy} onClick={() => setChosen(null)}>Отмена</button>
          <button type="button" className="btn-ink" disabled={busy}
            onClick={() => void perform(() => garminApi.import(chosen.id), 'Тренировка привязана к протоколу.')}>
            {busy ? <Spinner /> : 'Подтвердить привязку'}
          </button>
        </div>
      </Modal>}
    </article>
  )
}
