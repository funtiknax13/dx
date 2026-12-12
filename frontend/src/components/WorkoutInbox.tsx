import { useState } from 'react'
import { Link } from 'react-router-dom'
import type { Workout } from '../api/workouts'
import { formatDate, formatDistance, formatDuration, formatTime } from '../lib/format'
import { Modal } from './ui/Modal'
import { Spinner } from './ui/Spinner'
import { StatePanel } from './ui/StatePanel'

const labels = {
  ready: 'Можно отправить на проверку', choice: 'Выберите группу', pending: 'Ожидает проверки',
  imported: 'В протоколе', rejected: 'Отклонена', replaced: 'Заменена',
  occupied: 'Результат уже есть', unmatched: 'Не привязана',
}

const workoutDate = (iso: string | null) => formatDate(iso ?? undefined, {
  day: '2-digit', month: '2-digit', year: 'numeric', timeZone: 'Europe/Moscow',
})

interface Props {
  workouts: Workout[]
  connected: boolean
  hasMore: boolean
  busy: boolean
  error: string | null
  onLoadOlder: () => void
  onSubmit: (id: number, groupId: number, comment: string) => Promise<boolean>
}

/** Shared inbox and submission confirmation for every watch connector. */
export function WorkoutInbox({ workouts, connected, hasMore, busy, error, onLoadOlder, onSubmit }: Props) {
  const [chosen, setChosen] = useState<Workout | null>(null)
  const [groupId, setGroupId] = useState('')
  const [comment, setComment] = useState('')
  const selected = chosen?.candidates.find(candidate => String(candidate.group_id) === groupId)

  function choose(workout: Workout) {
    setChosen(workout)
    setGroupId(workout.group_id ? String(workout.group_id) : '')
    setComment('')
  }

  async function submit() {
    if (!chosen || !selected || busy) return
    if (await onSubmit(chosen.id, selected.group_id, comment)) setChosen(null)
  }

  return <section>
    <h2 className="font-display text-2xl">Тренировки за даты событий</h2>
    <p className="mt-2 mb-6 max-w-3xl text-sm leading-relaxed text-clay">
      Показываем занятия за дни, на которые на сайте создано событие. Выберите группу
      и отправьте тренировку на модерацию — даже если организатор ещё не загрузил протокол.
      Все результаты с часов проверяет модератор.
    </p>
    {workouts.length === 0 ? <StatePanel title="Нет тренировок за даты событий"
      description={connected ? 'Синхронизируйте занятия или загрузите более старые тренировки.' : 'Подключите часы, чтобы начать проверку.'} /> : (
      <div className="grid gap-4 lg:grid-cols-2">
        {workouts.map(workout => <div key={workout.id}
          className="flex flex-col rounded-xl2 border border-ink/[0.08] bg-white p-5 shadow-card">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <h3 className="min-w-0 break-words font-display text-lg">{workout.name}</h3>
            <span className="chip bg-ink/5 text-ink-600">{labels[workout.state]}</span>
          </div>
          <p className="mt-2 text-sm text-clay">{workoutDate(workout.started_at)} · {formatTime(workout.started_at)} МСК</p>
          <p className="mt-3 font-mono text-sm tabular">{formatDistance(workout.distance_km)} · {formatDuration(workout.duration_seconds)}</p>
          {workout.event_title && <p className="mt-3 text-sm text-ink">{workout.event_title} · {workout.group_name}</p>}
          <p className="mt-2 text-sm text-clay">{workout.reason}</p>
          <div className="mt-auto flex flex-wrap gap-3 pt-5">
            {workout.can_submit && connected && <button type="button" className="btn-ink btn-sm"
              disabled={busy} onClick={() => choose(workout)}>
              {workout.state === 'rejected' ? 'Отправить повторно' : 'Отправить на модерацию'}
            </button>}
            {workout.group_id && <Link to={`/groups/${workout.group_id}`} className="btn-ghost btn-sm">Открыть группу</Link>}
          </div>
        </div>)}
      </div>
    )}
    {connected && hasMore && <button type="button" className="btn-ghost mt-6" disabled={busy} onClick={onLoadOlder}>
      {busy ? <Spinner /> : 'Загрузить ещё тренировки'}
    </button>}
    {chosen && <Modal title="Отправить тренировку на модерацию?" onClose={() => setChosen(null)} closeDisabled={busy}>
      <p className="break-words text-sm text-ink-700">{chosen.name} · {formatDistance(chosen.distance_km)} · {formatDuration(chosen.duration_seconds)}</p>
      <label className="mt-5 block text-sm font-semibold" htmlFor="workout-group">Событие и группа</label>
      <select id="workout-group" className="field mt-2 w-full" value={groupId} disabled={busy}
        onChange={event => setGroupId(event.target.value)}>
        <option value="">Выберите группу</option>
        {chosen.candidates.map(candidate => <option key={candidate.group_id} value={candidate.group_id}>
          {candidate.event_title} · {candidate.group_name} · {formatDistance(candidate.distance_km)} · {formatTime(candidate.start_time)}{candidate.recommended ? ' — совпадают старт и дистанция' : ''}
        </option>)}
      </select>
      {selected && selected.warnings.length > 0 && <ul className="mt-3 list-disc space-y-1 pl-5 text-sm text-clay">
        {selected.warnings.map(warning => <li key={warning}>{warning}</li>)}
      </ul>}
      <label className="mt-4 block text-sm font-semibold" htmlFor="workout-comment">Комментарий модератору</label>
      <textarea id="workout-comment" className="field mt-2 w-full" rows={3} maxLength={1000}
        placeholder="Например: использовал навигацию по маршруту или были ошибки GPS"
        disabled={busy} value={comment} onChange={event => setComment(event.target.value)} />
      <p className="mt-4 text-sm leading-relaxed text-clay">Скачиваем исходный файл тренировки и отправляем его на проверку.
        Результат появится в публичном протоколе и статистике после подтверждения модератором.</p>
      {error && <p role="alert" className="mt-3 text-sm text-danger-600">{error}</p>}
      <div className="mt-5 flex flex-wrap gap-3">
        <button type="button" className="btn-ghost" disabled={busy} onClick={() => setChosen(null)}>Отмена</button>
        <button type="button" className="btn-ink" disabled={busy || !selected || !connected} onClick={() => void submit()}>
          {busy ? <Spinner /> : 'Подтвердить отправку'}
        </button>
      </div>
    </Modal>}
  </section>
}
