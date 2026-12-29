import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import { garminApi } from '../api/garmin'
import { watchAccountsApi, watchNames, type WatchProvider, type CorosRegion } from '../api/watchAccounts'
import { workoutsApi } from '../api/workouts'
import { WorkoutInbox } from '../components/WorkoutInbox'
import { useAuth } from '../auth/AuthContext'
import { Field, PasswordField, SelectField } from '../components/ui/Field'
import { PageLoader, Spinner } from '../components/ui/Spinner'
import { StatePanel } from '../components/ui/StatePanel'
import { formatDate, formatTime } from '../lib/format'
import { useAsync } from '../lib/useAsync'

async function dashboard(provider: WatchProvider) {
  const status = await watchAccountsApi.status(provider)
  const activities = status.connected ? await workoutsApi.list(provider) : []
  return { status, activities }
}

const watchDate = (iso: string | null) => formatDate(iso ?? undefined, {
  day: '2-digit', month: '2-digit', year: 'numeric', timeZone: 'Europe/Moscow',
})

export function WatchPilotPage({ provider = 'garmin' }: { provider?: WatchProvider }) {
  const name = watchNames[provider]
  const { user } = useAuth()
  const state = useAsync(async () => {
    const invite = new URLSearchParams(window.location.hash.slice(1)).get('invite')
    if (invite) {
      await workoutsApi.access(invite)
      window.history.replaceState(null, '', window.location.pathname + window.location.search)
    }
    return dashboard(provider)
  }, [user?.id, provider])
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [region, setRegion] = useState<CorosRegion>('eu')
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState(false)
  const inFlight = useRef(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  useEffect(() => {
    const meta = document.createElement('meta')
    meta.name = 'robots'
    meta.content = 'noindex, nofollow'
    document.head.appendChild(meta)
    return () => meta.remove()
  }, [])

  async function perform(action: () => Promise<unknown>, message: string) {
    if (inFlight.current) return false
    inFlight.current = true
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      await action()
      state.setData(await dashboard(provider))
      setNotice(message)
      return true
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось выполнить действие')
      try { state.setData(await dashboard(provider)) } catch { /* retain the last successful view */ }
      return false
    } finally {
      inFlight.current = false
      setBusy(false)
    }
  }

  async function prepareWorkout(id: number) {
    if (inFlight.current) throw new Error('Дождитесь завершения текущего действия')
    inFlight.current = true
    setBusy(true)
    setError(null)
    setNotice(null)
    try { return await workoutsApi.prepare(id) }
    finally { inFlight.current = false; setBusy(false) }
  }

  const connect = (event: FormEvent) => {
    event.preventDefault()
    const value = password
    setPassword('')
    void perform(() => watchAccountsApi.connect(provider, email.trim(), value, region), `Ответ ${name} получен.`)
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
      <StatePanel title={`Закрытый пилот ${name}`} tone="error"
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
          <h1 className="mt-4 font-display text-4xl sm:text-5xl">Тренировки {name}</h1>
          <p className="mt-4 max-w-2xl text-paper/70">
            Подключите {name}, найдите свою пробежку и отправьте её на проверку для события DH.
            Интеграция использует неофициальный API {name}.
          </p>
          <nav aria-label="Производитель часов" className="mt-6 flex flex-wrap gap-3">
            {(Object.keys(watchNames) as WatchProvider[]).map((value) => (
              <Link key={value} to={`/lab/${value}`} aria-current={value === provider ? 'page' : undefined}
                aria-disabled={busy} onClick={(event) => { if (busy) event.preventDefault() }}
                className={`chip ${value === provider ? 'bg-volt text-ink' : 'bg-paper/10 text-paper'}`}>
                {watchNames[value]}
              </Link>
            ))}
          </nav>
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
                {status.connected ? status.account_name ?? `${name} подключён`
                  : status.mfa_required ? `${name} запрашивает код подтверждения` : 'Аккаунт пока не подключён'}
              </p>
            </div>
            {(status.connected || status.mfa_required) && (
              <button type="button" className="btn-ghost btn-sm" disabled={busy}
                onClick={() => void perform(() => watchAccountsApi.disconnect(provider), 'Подключение отключено. Результаты в протоколе сохранены.')}>
                {status.mfa_required ? 'Отменить подключение' : `Отключить ${name}`}
              </button>
            )}
          </div>
          {status.last_error && !error && <p className="mt-3 text-sm text-danger-600">{status.last_error}</p>}
          {!status.connected && !status.mfa_required && (
            <form onSubmit={connect} className="mt-6 max-w-md space-y-4">
              <Field name="watch-email" label={provider === 'suunto' ? 'Email или имя пользователя Suunto' : `Email ${name}`} type={provider === 'suunto' ? 'text' : 'email'} required
                autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} disabled={busy} />
              <PasswordField name="watch-password" label={`Пароль ${name}`} required
                autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} disabled={busy} />
              {provider === 'coros' && <SelectField name="coros-region" label="Регион аккаунта COROS"
                hint="Выберите регион, указанный в COROS Training Hub."
                value={region} disabled={busy} onChange={(e) => setRegion(e.target.value as CorosRegion)}>
                  <option value="eu">Европа (EU)</option>
                  <option value="us">США / международный (US)</option>
                  <option value="cn">Китай (China)</option>
              </SelectField>}
              <p className="text-xs leading-relaxed text-clay">
                DH читает ваши тренировки. Данные в {name} не изменяются.
                Пароль передаётся серверу DH для входа в сервис часов.
                {provider === 'garmin'
                  ? ' При запросе кода данные входа временно хранятся в зашифрованном виде; подтверждение доступно 5 минут.'
                  : ' Пароль не сохраняется в базе.'}
                Сохранённая сессия шифруется; при истечении доступа потребуется повторный вход.
              </p>
              {provider === 'coros' && <p className="text-xs leading-relaxed text-clay">
                Вход в COROS Training Hub на другом устройстве может завершить эту сессию.
                В таком случае подключите аккаунт повторно.
              </p>}
              <button type="submit" className="btn-ink" disabled={busy}>
                {busy ? <><Spinner /> Подключаем…</> : `Подключить ${name}`}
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
                onClick={() => void perform(() => workoutsApi.sync(provider), 'Список тренировок обновлён.')}>
                {busy ? <Spinner /> : 'Синхронизировать'}
              </button>
              <p className="text-xs text-clay">{status.last_sync_at
                ? `Обновлено: ${watchDate(status.last_sync_at)}, ${formatTime(status.last_sync_at)} МСК`
                : 'Синхронизация ещё не выполнялась'}</p>
            </div>
          )}
        </section>

        <WorkoutInbox workouts={activities} connected={status.connected} hasMore={status.has_more}
          busy={busy} error={error}
          onPrepare={prepareWorkout}
          onLoadOlder={() => void perform(() => workoutsApi.sync(provider, true), 'Загружены более старые тренировки.')}
          onSubmit={(id, payload, images, manual) => perform(
            () => workoutsApi.submitPrepared(id, payload, images, manual), 'Тренировка отправлена на модерацию.',
          )} />
      </div>
    </article>
  )
}
