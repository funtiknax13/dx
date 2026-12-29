import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import type { Workout, WorkoutPrepared, WorkoutSubmission } from '../api/workouts'
import { formatDate, formatDistance, formatDuration, formatTime } from '../lib/format'
import { Field } from './ui/Field'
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
const inputTime = (seconds: number | null) => seconds == null ? ''
  : `${Math.floor(seconds / 3600)}:${String(Math.floor(seconds % 3600 / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`

interface Props {
  workouts: Workout[]
  connected: boolean
  hasMore: boolean
  busy: boolean
  error: string | null
  onLoadOlder: () => void
  onPrepare: (id: number) => Promise<WorkoutPrepared>
  onSubmit: (id: number, data: WorkoutSubmission, images: File[], manual: boolean) => Promise<boolean>
}

/** Prepare -> review/edit -> submit. Original evidence is kept on the server. */
export function WorkoutInbox({ workouts, connected, hasMore, busy, error, onLoadOlder, onPrepare, onSubmit }: Props) {
  const [chosen, setChosen] = useState<Workout | null>(null)
  const [prepared, setPrepared] = useState<WorkoutPrepared | null>(null)
  const [stage, setStage] = useState<'preparing' | 'failed' | 'editing'>('preparing')
  const [manual, setManual] = useState(false)
  const [groupId, setGroupId] = useState('')
  const [distance, setDistance] = useState('')
  const [duration, setDuration] = useState('')
  const [fullDistance, setFullDistance] = useState(false)
  const [comment, setComment] = useState('')
  const [images, setImages] = useState<File[]>([])
  const [localError, setLocalError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [slow, setSlow] = useState(false)
  const active = useRef(false)
  const working = busy || submitting || (chosen !== null && stage === 'preparing')
  const selected = chosen?.candidates.find(candidate => String(candidate.group_id) === groupId)

  useEffect(() => {
    setSlow(false)
    if (!working) return
    const timer = window.setTimeout(() => setSlow(true), 15000)
    return () => window.clearTimeout(timer)
  }, [working, stage])

  async function choose(workout: Workout) {
    if (active.current || busy) return
    active.current = true
    setChosen(workout)
    setStage('preparing')
    setPrepared(null)
    setLocalError(null)
    setManual(false)
    setFullDistance(false)
    setComment('')
    setImages([])
    try {
      const data = await onPrepare(workout.id)
      setPrepared(data)
      setChosen(data.workout)
      setGroupId(data.workout.group_id ? String(data.workout.group_id) : '')
      setDistance(data.distance_km == null ? '' : String(data.distance_km))
      setDuration(inputTime(data.duration_seconds))
      setStage(data.ready ? 'editing' : 'failed')
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : 'Не удалось проверить тренировку')
      setStage('failed')
    } finally { active.current = false }
  }

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (!chosen || !prepared || !selected || working || active.current) return
    setLocalError(null)
    const km = Number(distance.replace(',', '.'))
    if (!Number.isFinite(km) || km <= 0 || km > 1000) {
      setLocalError('Укажите дистанцию от 0 до 1000 км'); return
    }
    if (!/^\d{1,3}:[0-5]\d:[0-5]\d$/.test(duration.trim())) {
      setLocalError('Укажите время в формате Ч:ММ:СС, например 2:05:00'); return
    }
    const [hours, minutes, seconds] = duration.trim().split(':').map(Number)
    const total = hours * 3600 + minutes * 60 + seconds
    if (total <= 0 || total / (fullDistance ? selected.distance_km : km) < 90) {
      setLocalError('Проверьте время в формате Ч:ММ:СС: указан слишком быстрый темп.'); return
    }
    if (manual && images.length === 0) {
      setLocalError('Добавьте скриншот с датой, дистанцией, временем и треком.'); return
    }
    active.current = true
    setSubmitting(true)
    try {
      const ok = await onSubmit(chosen.id, {
        group_id: selected.group_id, preparation_token: prepared.token,
        distance_km: km, duration_seconds: total, full_distance: fullDistance,
        comment: comment.trim() || null,
      }, images, manual)
      if (ok) setChosen(null)
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : 'Не удалось отправить результат')
    } finally { active.current = false; setSubmitting(false) }
  }

  return <section>
    <h2 className="font-display text-2xl">Тренировки за даты событий</h2>
    <p className="mt-2 mb-6 max-w-3xl text-sm leading-relaxed text-clay">
      Показываем занятия всех типов за дни событий. Беговые выделены отдельно.
      Выберите тренировку: сначала проверим файл, затем можно будет уточнить результат.
      Все результаты проверяет модератор; участие в протоколе заранее не требуется.
    </p>
    {workouts.length === 0 ? <StatePanel title="Нет тренировок за даты событий"
      description={connected ? 'Синхронизируйте занятия или загрузите более старые тренировки.' : 'Подключите часы, чтобы начать проверку.'} /> : (
      <div className="grid gap-4 lg:grid-cols-2">
        {workouts.map(workout => <div key={workout.id}
          className={`flex flex-col rounded-xl2 border bg-white p-5 shadow-card ${workout.sport === 'running' ? 'border-ink/25' : 'border-ink/[0.08]'}`}>
          <div className="flex flex-wrap items-start justify-between gap-3">
            <h3 className="min-w-0 break-words font-display text-lg">{workout.name}</h3>
            <span className="chip bg-ink/5 text-ink-600">{labels[workout.state]}</span>
          </div>
          <p className="mt-2 text-xs text-clay">{workout.sport === 'running' ? 'Беговая тренировка' : `Тип занятия: ${workout.activity_type}`}</p>
          <p className="mt-2 text-sm text-clay">{workoutDate(workout.started_at)} · {formatTime(workout.started_at)} МСК</p>
          <p className="mt-3 font-mono text-sm tabular">{formatDistance(workout.distance_km)} · {formatDuration(workout.duration_seconds)}</p>
          {workout.event_title && <p className="mt-3 text-sm text-ink">{workout.event_title} · {workout.group_name}</p>}
          <p className="mt-2 text-sm text-clay">{workout.reason}</p>
          <div className="mt-auto flex flex-wrap gap-3 pt-5">
            {workout.can_submit && connected && <button type="button" className="btn-ink btn-sm"
              disabled={working} onClick={() => void choose(workout)}>
              {workout.state === 'rejected' ? 'Отправить повторно' : 'Отправить на модерацию'}
            </button>}
            {workout.group_id && <Link to={`/groups/${workout.group_id}`} className="btn-ghost btn-sm">Открыть группу</Link>}
          </div>
        </div>)}
      </div>
    )}
    {connected && hasMore && <button type="button" className="btn-ghost mt-6" disabled={working} onClick={onLoadOlder}>
      {busy ? <Spinner /> : 'Загрузить ещё тренировки'}
    </button>}
    {chosen && <Modal title={stage === 'preparing' ? 'Проверяем тренировку' : stage === 'failed' ? 'Файл не удалось подготовить' : 'Отправить тренировку на модерацию?'}
      onClose={() => setChosen(null)} closeDisabled={working}>
      <p className="break-words text-sm text-ink-700">{chosen.name}</p>
      {stage === 'preparing' && <p role="status" aria-live="polite" className="mt-5 flex items-center gap-3 text-sm"><Spinner /> Загружаем и проверяем файл тренировки…</p>}
      {stage === 'failed' && <div className="mt-5 space-y-4">
        <p role="alert" className="text-sm text-danger-600">{prepared?.error ?? localError}</p>
        <p className="text-sm text-clay">Можно повторить проверку{prepared ? ' или отправить результат вручную со скриншотом.' : '.'}</p>
        <div className="flex flex-wrap gap-3">
          {prepared && <button className="btn-ink" onClick={() => { setManual(true); setLocalError(null); setStage('editing') }}>Отправить вручную</button>}
          <button className="btn-ghost" onClick={() => void choose(chosen)}>Повторить проверку</button>
        </div>
      </div>}
      {stage === 'editing' && prepared && <form onSubmit={submit} className="mt-5 space-y-4" aria-busy={submitting}>
        <div>
          <label className="field-label" htmlFor="workout-group">Событие и группа</label>
          <select id="workout-group" className="field w-full" value={groupId} disabled={working} required
            onChange={event => {
              const next = chosen.candidates.find(c => String(c.group_id) === event.target.value)
              setGroupId(event.target.value)
              if (fullDistance && next) setDistance(String(next.distance_km))
            }}>
            <option value="">Выберите группу</option>
            {chosen.candidates.map(c => <option key={c.group_id} value={c.group_id}>{c.event_title} · {c.group_name} · {formatDistance(c.distance_km)}</option>)}
          </select>
          {selected && selected.warnings.length > 0 && <ul className="mt-3 list-disc space-y-1 pl-5 text-sm text-clay">{selected.warnings.map(w => <li key={w}>{w}</li>)}</ul>}
        </div>
        <Field name="workout-distance" label="Дистанция, км" inputMode="decimal" required disabled={working}
          value={distance} onChange={e => { setDistance(e.target.value); setFullDistance(false) }} />
        <button type="button" className="btn-ghost btn-sm" disabled={working || !selected}
          aria-pressed={fullDistance} onClick={() => { if (selected) { setDistance(String(selected.distance_km)); setFullDistance(true) } }}>
          {fullDistance ? 'Подставлена дистанция группы' : 'Пробежал всю дистанцию'}
        </button>
        <Field name="workout-duration" label="Время прохождения DX" required disabled={working}
          value={duration} placeholder="2:05:00" onChange={e => setDuration(e.target.value)}
          hint={manual ? 'Введите время в формате Ч:ММ:СС по скриншоту.' : prepared.duration_kind === 'timer'
            ? 'Подставлено время таймера без записанных пауз. Можно уточнить время именно DX.'
            : 'В файле нет достоверных сведений о паузах. Подставлено общее время — при необходимости уточните его.'} />
        {!manual && <p className="text-xs leading-relaxed text-clay">По файлу: {formatDistance(prepared.distance_km)} · {formatDuration(prepared.duration_seconds)}.
          {prepared.elapsed_seconds != null && <> Общее время: {formatDuration(prepared.elapsed_seconds)}.</>}</p>}
        {manual && <div>
          <label className="field-label" htmlFor="workout-images">Скриншоты результата</label>
          <input id="workout-images" className="field" type="file" accept="image/png,image/jpeg,image/webp" multiple disabled={working}
            onChange={e => {
              const files = Array.from(e.target.files ?? [])
              const valid = files.filter(f => ['image/png', 'image/jpeg', 'image/webp'].includes(f.type))
              setImages(prev => [...prev, ...valid])
              if (valid.length !== files.length) setLocalError('Скриншоты должны быть JPG, PNG или WEBP')
              e.target.value = ''
            }} />
          <p className="mt-1 text-xs text-clay">Нужны дата и время старта, дистанция, время пробежки и трек.</p>
          {images.map((image, i) => <div key={`${image.name}-${i}`} className="mt-2 flex items-center justify-between gap-3 text-xs">
            <span className="truncate">{image.name}</span><button type="button" className="btn-ghost btn-sm" disabled={working} onClick={() => setImages(prev => prev.filter((_, n) => n !== i))}>Удалить</button>
          </div>)}
        </div>}
        <div>
          <label className="field-label" htmlFor="workout-comment">Комментарий модератору</label>
          <textarea id="workout-comment" className="field w-full" rows={3} maxLength={1000} disabled={working}
            placeholder="Например: использовал навигацию, сбой GPS или бежал до старта из дома"
            value={comment} onChange={event => setComment(event.target.value)} />
        </div>
        <p className="text-xs leading-relaxed text-clay">Исходные данные и изменения будут видны модератору. Результат станет официальным после подтверждения.</p>
        {(localError || error) && <p role="alert" className="text-sm text-danger-600">{localError ?? error}</p>}
        <div className="flex flex-wrap gap-3">
          <button type="button" className="btn-ghost" disabled={working} onClick={() => setChosen(null)}>Отмена</button>
          <button type="submit" className="btn-ink" disabled={working || !selected}>
            {submitting ? <><Spinner /> Отправляем результат на модерацию…</> : 'Подтвердить отправку'}
          </button>
        </div>
      </form>}
      {slow && working && <p role="status" className="mt-4 text-sm text-clay">Это занимает больше времени, чем обычно. Пожалуйста, подождите.</p>}
    </Modal>}
  </section>
}
