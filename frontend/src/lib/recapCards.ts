import logoLight from '../assets/brand/logo-full-light.png'
import logoDark from '../assets/brand/logo-full-dark.png'
import { plural } from './format'

export interface RecapRunner {
  runner_id: number
  name: string
  finishes: number
  kilometers: number
  starts: number
  dnf_count: number
}

export interface YearRecap {
  is_invitation: boolean
  year: number
  through: string
  runner: RecapRunner
  participants: number
  outperformed_percent: number | null
  same_finishes: RecapRunner[]
  same_finishes_total: number
  kilometer_peers: RecapRunner[]
  exact_kilometers: boolean
  lifetime_finishes: number | null
  earned_milestones: number[]
  next_milestone: number | null
  remaining: number | null
  history_complete: boolean
  longest_streak: number
  streak_since: string | null
}

export interface RecapCard { title: string; lines: string[]; number?: string; caption?: string }
export const km = (value: number) => value.toLocaleString('ru-RU', { maximumFractionDigits: 1 })

export function recapCards(data: YearRecap): RecapCard[] {
  if (data.is_invitation) return [{
    title: 'ВРЕМЯ ДЛЯ DX', number: String(data.year + 1), caption: 'БЕЖАТЬ. ОБЩАТЬСЯ. БЫТЬ ВМЕСТЕ.',
    lines: ['Большие истории начинаются', 'с одного воскресенья.',
      'Первый старт или возвращение —', 'приходи бежать с нами.'],
  }]
  const { runner: r } = data
  const earned = data.earned_milestones[data.earned_milestones.length - 1]
  const peers = data.same_finishes.map(p => `${p.name} · ${km(p.kilometers)} км`)
  const remainingPeers = data.same_finishes_total - peers.length
  const kilometerPeers = data.kilometer_peers.map(p => `${p.name} · ${km(p.kilometers)} км`)
  return [
    { title: 'ТВОЙ ГОД С DX', number: String(data.year), caption: 'Каждый старт — часть твоей истории.',
      lines: ['Пробежки. Люди. Воскресенья.', 'Давай вспомним, как это было.'] },
    { title: 'ТЫ ВЫХОДИЛ НА СТАРТ', number: String(r.starts), caption: 'УЧТЁННЫХ СТАРТОВ ЗА ГОД',
      lines: [`Полных DX: ${r.finishes}.`, `DNF по протоколам: ${r.dnf_count}.`,
        'Каждый выход на старт — часть твоей истории.'] },
    { title: 'ТВОИ ПОЛНЫЕ DX', number: String(r.finishes), caption: 'ПОЛНЫХ DX ЗА ГОД',
      lines: data.outperformed_percent ? [
        `По количеству полных DX ты опередил`, `${data.outperformed_percent}% других участников года.`,
      ] : ['Каждый финиш в зачёт.', 'Каждый раз — вместе с клубом.'] },
    { title: 'ТВОЙ ПУТЬ ЗА ГОД', number: km(r.kilometers), caption: 'КИЛОМЕТРОВ С DX',
      lines: ['Дистанции подтверждённых полных DX.', 'Из маленьких шагов складывается большой год.'] },
    { title: 'ТВОЯ ЛУЧШАЯ СЕРИЯ', number: String(data.longest_streak), caption: `ПОЛНЫХ DX ПОДРЯД В ${data.year}`,
      lines: data.streak_since ? [
        'Максимальная серия внутри года.',
      ] : ['За этот год пока нет протоколов', 'для расчёта серии. Исходные итоги не учитываются.'] },
    { title: 'В ОДНОМ РИТМЕ', number: String(r.finishes), caption: 'СТОЛЬКО ЖЕ ПОЛНЫХ DX',
      lines: peers.length ? [...peers,
        ...(remainingPeers > 0
          ? [`И ещё ${remainingPeers} ${plural(remainingPeers, 'участник', 'участника', 'участников')} с тем же числом финишей.`] : []),
        'Среди них — ближайшие к тебе по километрам.',
      ] : ['В этом году такое число полных DX', 'только у тебя. Твой собственный ритм!'] },
    { title: data.exact_kilometers ? 'НА ОДНОЙ ДИСТАНЦИИ' : 'РЯДОМ ПО КИЛОМЕТРАМ',
      number: km(r.kilometers), caption: 'ТВОИ КИЛОМЕТРЫ С DX',
      lines: kilometerPeers.length ? [...kilometerPeers,
        data.exact_kilometers ? 'Столько же километров за год — до десятых.' : 'Ближайшие к тебе по километрам за год.',
      ] : ['Каждый километр — общая история клуба.', 'Спасибо, что ты её часть.'] },
    { title: earned ? 'ТВОЙ ЮБИЛЕЙ В ЭТОМ ГОДУ' : 'СЛЕДУЮЩАЯ ВЕРШИНА',
      number: String(earned ?? data.next_milestone ?? r.finishes),
      caption: earned ? 'ПОЛНЫХ DX ЗА ВСЁ ВРЕМЯ' : data.next_milestone ? 'DX — СЛЕДУЮЩИЙ ЮБИЛЕЙ' : 'ПОЛНЫХ DX В ЭТОМ ГОДУ',
      lines: earned ? [
        'Эту отметку ты прошёл именно в этом году.',
        ...(data.earned_milestones.length > 1 ? [`Юбилеи года: ${data.earned_milestones.join(', ')} DX.`] : []),
        'Дальше — больше.',
      ] : data.remaining !== null ? [
        `Сейчас у тебя ${data.lifetime_finishes} полных DX.`,
        `До следующего юбилея осталось: ${data.remaining}.`, 'Увидимся на следующем старте!',
      ] : ['Год уже оставил свой след.', 'Историю до запуска сайта ещё дополняем.'] },
    { title: `ЭТО БЫЛ ТВОЙ ${data.year}`, number: String(r.finishes), caption: `ПОЛНЫХ DX  /  ${km(r.kilometers)} КМ`,
      lines: [`Стартов: ${r.starts}. DNF по протоколам: ${r.dnf_count}.`,
        `Максимальная серия: ${data.longest_streak} DX подряд.`,
        earned ? `Юбилей года — ${earned} DX.` : 'Ещё один год в истории клуба.',
        'Спасибо за этот год.', 'Увидимся на следующем старте!'] },
  ]
}

const loadImage = (src: string): Promise<HTMLImageElement> => new Promise((resolve, reject) => {
  const img = new Image()
  img.onload = () => resolve(img)
  img.onerror = () => reject(new Error('Не удалось загрузить логотип. Обнови страницу.'))
  img.src = src
})

/** Preview and export share the very same pixels, including the actual club logo. */
export async function renderRecap(data: YearRecap, index: number, home: string): Promise<Blob> {
  const cards = recapCards(data)
  const framed = index === 0 || index === cards.length - 1
  await Promise.all([
    document.fonts.load('900 80px Montserrat', 'Итоги года DX 0123456789'),
    document.fonts.load('500 30px "JetBrains Mono"', 'Полные финиши 2026'),
    document.fonts.load('600 30px "JetBrains Mono"', 'Каждый старт часть твоей истории DX'),
    document.fonts.load('600 40px Montserrat', data.runner.name),
    document.fonts.load('500 34px Montserrat', 'Пробежки люди воскресенья'),
    document.fonts.load('800 49px Montserrat', data.runner.name),
  ])
  const logo = await loadImage(framed ? logoLight : logoDark)
  const canvas = document.createElement('canvas')
  canvas.width = 1080
  canvas.height = 1920
  const ctx = canvas.getContext('2d')
  if (!ctx) throw new Error('Браузер не поддерживает сохранение карточек.')
  const paper = '#f6f6f5'
  const ink = '#0e0e0d'
  const muted = '#62625d'
  const bandMuted = '#bcbcb6'
  ctx.fillStyle = paper
  ctx.fillRect(0, 0, 1080, 1920)
  if (framed) {
    ctx.fillStyle = ink
    ctx.fillRect(0, 0, canvas.width, 330)
    ctx.fillRect(0, 1670, canvas.width, canvas.height - 1670)
  }
  const drawFrame = (color: string) => {
    ctx.strokeStyle = color
    ctx.lineWidth = 5
    ctx.strokeRect(26, 26, 1028, 1868)
    ctx.lineWidth = 1
    ctx.strokeRect(42, 42, 996, 1836)
  }
  drawFrame(ink)
  if (framed) {
    // Keep the frame visible over both the white body and the black bands.
    ctx.save()
    ctx.beginPath()
    ctx.rect(0, 0, canvas.width, 330)
    ctx.rect(0, 1670, canvas.width, canvas.height - 1670)
    ctx.clip()
    drawFrame(paper)
    ctx.restore()
  }
  ctx.drawImage(logo, 280, 92, 520, 520 * logo.height / logo.width)
  ctx.textAlign = 'center'

  const text = (value: string, y: number, size = 40, weight = 600, color = ink, mono = false) => {
    ctx.fillStyle = color
    ctx.font = `${weight} ${size}px ${mono ? '"JetBrains Mono"' : 'Montserrat'}`
    // Fit long names and large lifetime totals without clipping or stretching.
    while (ctx.measureText(value).width > 900 && size > 8) {
      size -= 1
      ctx.font = `${weight} ${size}px ${mono ? '"JetBrains Mono"' : 'Montserrat'}`
    }
    ctx.fillText(value, canvas.width / 2, y)
  }
  const wrapLines = (value: string, size: number) => {
    ctx.font = `500 ${size}px Montserrat`
    const words = value.split(' ')
    const lines: string[] = []
    let line = ''
    for (const word of words) {
      const next = line ? `${line} ${word}` : word
      if (ctx.measureText(next).width > 890 && line) {
        lines.push(line)
        line = word
      } else line = next
    }
    lines.push(line)
    return lines
  }
  text(data.is_invitation ? `DАЙ ХАРD  /  ${data.year + 1}`
    : `ИТОГИ ГОДА  /  ${data.year}  /  ${String(index + 1).padStart(2, '0')}`, 290, 25, 500, framed ? bandMuted : muted, true)
  const card = cards[index]
  text(card.title, 400, 48, 900)
  text(card.number ?? '', 760, 250, 900)
  text(card.caption ?? '', 840, 30, 600, muted, true)
  ctx.beginPath()
  ctx.moveTo(360, 905)
  ctx.lineTo(720, 905)
  ctx.stroke()
  text(data.is_invitation ? 'Начнём год вместе?' : data.runner.name, 995, 49, 800)
  let bodySize = 34
  let paragraphs = card.lines.map(line => wrapLines(line, bodySize))
  const bodyHeight = () => paragraphs.reduce((height, lines) => height + lines.length * bodySize * 1.5 + 10, 0)
  while (bodyHeight() > 500 && bodySize > 20) {
    bodySize -= 2
    paragraphs = card.lines.map(line => wrapLines(line, bodySize))
  }
  let y = 1100
  for (const lines of paragraphs) {
    for (const line of lines) {
      text(line, y, bodySize, 500)
      y += bodySize * 1.5
    }
    y += 10
  }

  // A quiet winter route motif; no additional typefaces or stock artwork.
  ctx.save()
  ctx.globalAlpha = 0.17
  ctx.strokeStyle = ink
  ctx.lineWidth = 3
  ctx.beginPath()
  ctx.moveTo(90, 1595)
  ctx.bezierCurveTo(240, 1450, 350, 1690, 530, 1530)
  ctx.bezierCurveTo(690, 1390, 810, 1630, 990, 1480)
  ctx.stroke()
  for (let n = 0; n < 24; n++) {
    const x = 100 + ((n * 173) % 880)
    const sy = 1430 + ((n * 47) % 230)
    ctx.beginPath()
    ctx.moveTo(x - 5, sy)
    ctx.lineTo(x + 5, sy)
    ctx.moveTo(x, sy - 5)
    ctx.lineTo(x, sy + 5)
    ctx.stroke()
  }
  ctx.restore()
  const fullYear = data.through.endsWith('12-31')
  text(data.is_invitation ? 'DАЙ ХАРD · ЧЕБОКСАРЫ'
    : fullYear ? 'ПО УЧТЁННЫМ ДАННЫМ КЛУБА' : `ПО ДАННЫМ НА ${data.through.split('-').reverse().join('.')}`,
    1710, 21, 500, framed ? bandMuted : muted, true)
  if (!data.is_invitation && !data.history_complete) text('Историю до запуска сайта ещё дополняем.', 1750, 23, 500, framed ? bandMuted : muted)
  text(home.replace(/^https?:\/\//, '').replace(/\/$/, ''), 1820, 28, 600, framed ? paper : ink, true)
  return new Promise((resolve, reject) => canvas.toBlob(
    blob => blob ? resolve(blob) : reject(new Error('Не удалось сохранить карточку. Попробуй ещё раз.')), 'image/png',
  ))
}
