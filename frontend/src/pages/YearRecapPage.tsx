import { useEffect, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api } from '../api/client'
import { km, recapCards, renderRecap } from '../lib/recapCards'
import type { YearRecap } from '../lib/recapCards'
import { useAuth } from '../auth/AuthContext'
import { plural } from '../lib/format'
import { markRecapSeen } from '../lib/recapReminder'

export function YearRecapPage() {
  const { year = '2026' } = useParams()
  const { user } = useAuth()
  const [data, setData] = useState<YearRecap | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [index, setIndex] = useState(0)
  const [image, setImage] = useState<{ url: string; file: File } | null>(null)
  const [exportError, setExportError] = useState('')
  const [notice, setNotice] = useState('')
  const [sharing, setSharing] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const touchX = useRef<number | null>(null)
  const home = new URL('/', window.location.origin).href

  useEffect(() => {
    if (user && data && image && data.runner.runner_id === user.id && String(data.year) === year) {
      markRecapSeen(user.id, data.year)
    }
  }, [user, data, image, year])

  useEffect(() => {
    const oldTitle = document.title
    document.title = `Твой ${year} с DX`
    const robots = document.createElement('meta')
    robots.name = 'robots'
    robots.content = 'noindex, nofollow'
    document.head.appendChild(robots)
    return () => { document.title = oldTitle; robots.remove() }
  }, [year])

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError('')
    setData(null)
    setIndex(0)
    if (user) {
      void api.get<YearRecap>(`/recap/${year}`, { signal: controller.signal }).then(value => {
        if (!controller.signal.aborted) setData(value)
      }).catch(e => {
        if (!controller.signal.aborted) setError(e instanceof Error ? e.message : 'Не удалось загрузить итоги')
      }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    }
    return () => { controller.abort() }
  }, [year, user, attempt])

  useEffect(() => {
    let active = true
    let url = ''
    setImage(null)
    setExportError('')
    setNotice('')
    if (data) {
      void renderRecap(data, index, home).then(blob => {
        if (!active) return
        url = URL.createObjectURL(blob)
        const filename = data.is_invitation ? `DX-${data.year + 1}-prisoedinyaysya.png`
          : `DX-${data.year}-${data.runner.runner_id}-${index + 1}.png`
        setImage({ url, file: new File([blob], filename, { type: 'image/png' }) })
      }).catch(e => { if (active) setExportError(e instanceof Error ? e.message : 'Не удалось создать карточку') })
    }
    return () => { active = false; if (url) URL.revokeObjectURL(url) }
  }, [data, index, home, attempt])

  const download = () => {
    if (!image) return
    const a = document.createElement('a')
    a.href = image.url
    a.download = image.file.name
    a.click()
  }
  const share = async () => {
    if (!image || !data) return
    setSharing(true)
    setNotice('')
    try {
      const files = [image.file]
      if (navigator.canShare?.({ files }) && navigator.share) {
        await navigator.share({ files,
          title: data.is_invitation ? `${data.year + 1} — время для DX` : `Мой ${year} с DX`,
          text: data.is_invitation ? `В ${data.year + 1} — больше поводов бегать вместе. Присоединяйся к DX!`
            : `Мой год с DX: ${data.runner.starts} стартов, ${data.runner.finishes} полных DX и ${km(data.runner.kilometers)} км. Лучшая серия — ${data.longest_streak} DX подряд.`, url: home })
      } else {
        download()
        try {
          await navigator.clipboard.writeText(home)
          setNotice('Карточка сохранена, ссылка на главную скопирована. Прикрепи их к сообщению.')
        } catch { setNotice('Карточка сохранена. Скопируй ссылку на главную ниже и добавь к сообщению.') }
      }
    } catch (e) {
      if (!(e instanceof DOMException && e.name === 'AbortError')) {
        setNotice('Не удалось отправить. Сохрани PNG и добавь ссылку на главную к сообщению.')
      }
    } finally { setSharing(false) }
  }

  const cards = data ? recapCards(data) : []
  return (
    <div className="mx-auto max-w-5xl px-4 py-4 md:py-12">
      <div className="mb-4 text-center md:mb-7">
        <div>
          <p className="mb-1 font-mono text-xs uppercase tracking-widest text-ink-600 md:mb-2">DАЙ ХАРD · Чебоксары</p>
          <h1 className="text-2xl font-black md:text-5xl">Твой {year} с DX</h1>
        </div>
      </div>
      {loading && <p role="status" className="py-8 font-mono text-sm">Собираем итоги…</p>}
      {error && <div role="alert" className="card p-6"><p>{error}</p><button className="btn-ghost mt-4" onClick={() => setAttempt(v => v + 1)}>Повторить</button></div>}
      {data && <div className="grid items-start gap-7 md:grid-cols-[minmax(0,420px)_1fr]">
        <div className="recap-viewer">
          <div className="relative aspect-[9/16] overflow-hidden rounded-xl border border-ink/15 bg-paper-soft shadow-card"
            onTouchStart={e => { touchX.current = e.changedTouches[0].clientX }}
            onTouchEnd={e => {
              if (touchX.current === null) return
              const diff = e.changedTouches[0].clientX - touchX.current
              if (Math.abs(diff) > 60) setIndex(i => Math.max(0, Math.min(cards.length - 1, i + (diff < 0 ? 1 : -1))))
              touchX.current = null
            }}>
            {image ? <img src={image.url} alt={`${cards[index].title}. ${cards[index].number} ${cards[index].caption}. ${data.is_invitation ? 'Начнём год вместе?' : data.runner.name}. ${cards[index].lines.join(' ')}`} className="h-full w-full" />
              : <div className="absolute inset-0 flex items-center justify-center p-8 text-center" role={exportError ? 'alert' : 'status'}>
                {exportError || 'Готовим карточку…'}
                {exportError && <button className="btn-ghost ml-2" onClick={() => setAttempt(v => v + 1)}>Повторить</button>}
              </div>}
          </div>
          {cards.length > 1 && <div className="mt-3 flex items-center justify-between gap-2 md:mt-4">
            <button className="btn-ghost min-h-11" disabled={index === 0 || sharing} onClick={() => setIndex(i => i - 1)} aria-label="Предыдущая карточка">←</button>
            <span className="font-mono text-sm" aria-live="polite">{index + 1} / {cards.length}</span>
            <button className="btn-ghost min-h-11" disabled={index === cards.length - 1 || sharing} onClick={() => setIndex(i => i + 1)} aria-label="Следующая карточка">→</button>
          </div>}
        </div>
        <div className="card p-6 text-center md:sticky md:top-24">
          <p className="mb-2 font-mono text-xs uppercase tracking-wider text-ink-600">{data.is_invitation ? 'Всё начинается со старта' : 'Итоги участника'}</p>
          <h2 className="mb-3 break-words text-2xl">{data.runner.name}</h2>
          <p className="mb-6 text-sm leading-relaxed text-ink-600">{data.is_invitation
            ? `За ${data.year} год пока нет подтверждённых полных DX. А впереди — новые старты! Поделись приглашением с друзьями и приходи бежать вместе.`
            : 'Листай карточки и делись любимыми. Сохраняется изображение в полном качестве, со ссылкой на главную DX.'}</p>
          {data.is_invitation && <Link className="btn-primary mb-4" to="/events">Посмотреть события</Link>}
          <div className="flex flex-wrap justify-center gap-3">
            <button className="btn-primary" disabled={!image || sharing} onClick={() => void share()}>{sharing ? 'Отправляем…' : 'Поделиться'}</button>
            <button className="btn-ghost" disabled={!image || sharing} onClick={download}>Сохранить PNG</button>
          </div>
          <p className="mt-5 break-all text-xs text-ink-600">Ссылка для сообщения: <a className="underline" href={home}>{home}</a></p>
          {notice && <p role="status" className="mt-4 text-sm leading-relaxed">{notice}</p>}
          {!data.is_invitation && <p className="mt-6 border-t border-ink/10 pt-4 text-xs leading-relaxed text-ink-600">
            По учтённым данным клуба на {data.through.split('-').reverse().join('.')}. {data.participants} {plural(data.participants, 'участник', 'участника', 'участников')} с полными DX за год.
            {!data.history_complete && ' Историю до запуска сайта ещё дополняем; итоги могут быть неполными.'}
            {' '}Сравнение — по числу финишей, без учёта скорости. Совпадения по километрам — до десятых.
            {' '}Старты включают подтверждённые участия, в том числе DNF. В исходных данных до запуска сайта известны только годовые полные DX; DNF учитываются по протоколам.
            {' '}Максимальная серия считается только по протоколам внутри {data.year} года
            {data.streak_since ? `, начиная с ${data.streak_since.split('-').reverse().join('.')}` : ''}.
          </p>}
        </div>
      </div>}
    </div>
  )
}
