import { Link } from 'react-router-dom'
import banner from '../assets/recap/year-2026-banner.png'
import { RECAP_URL, RECAP_YEAR } from '../lib/recapReminder'
import { IconArrow } from './ui/icons'

export function YearRecapBanner() {
  return (
    <Link to={RECAP_URL} aria-label={`Посмотреть мои итоги ${RECAP_YEAR} года`}
      className="group mt-6 block overflow-hidden rounded-xl2 border border-ink/10 bg-ink text-paper shadow-card transition hover:shadow-lift md:grid md:grid-cols-[minmax(0,1.15fr)_minmax(0,1fr)]">
      <img src={banner} alt="" width={1774} height={887} loading="lazy" decoding="async"
        className="block h-auto w-full self-center" />
      <div className="flex flex-col items-center justify-center gap-4 px-5 py-5 text-center sm:px-7 md:items-start md:text-left">
        <div>
          <h2 className="text-xl font-extrabold">Твой {RECAP_YEAR} с DX</h2>
          <p className="mt-1 text-sm text-paper/70">Старты, километры и люди, с которыми прошёл этот год.</p>
        </div>
        <span className="btn-volt shrink-0 group-hover:bg-white">
          Посмотреть мои итоги <IconArrow width={16} height={16} />
        </span>
      </div>
    </Link>
  )
}
