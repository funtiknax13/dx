import { useEffect } from 'react'
import { Navigate, Route, Routes, useLocation } from 'react-router-dom'
import { Layout } from './components/Layout'
import { ProtectedRoute } from './components/ProtectedRoute'
import { EventsPage } from './pages/EventsPage'
import { EventDetailPage } from './pages/EventDetailPage'
import { GroupDetailPage } from './pages/GroupDetailPage'
import { RatingPage } from './pages/RatingPage'
import { ContestsListPage } from './pages/ContestsListPage'
import { ContestDetailPage } from './pages/ContestDetailPage'
import { LoginPage } from './pages/LoginPage'
import { RegisterPage } from './pages/RegisterPage'
import { VerifyEmailPage } from './pages/VerifyEmailPage'
import { ForgotPasswordPage } from './pages/ForgotPasswordPage'
import { ResetPasswordPage } from './pages/ResetPasswordPage'
import { ProfilePage } from './pages/ProfilePage'
import { SurveyPage } from './pages/SurveyPage'
import { SupportPage } from './pages/SupportPage'
import { SupportTicketPage } from './pages/SupportTicketPage'
import { PublicProfilePage } from './pages/PublicProfilePage'
import { PrivacyPolicyPage } from './pages/PrivacyPolicyPage'
import { NotFoundPage } from './pages/NotFoundPage'
import { WatchPilotPage } from './pages/WatchPilotPage'
import { YearRecapPage } from './pages/YearRecapPage'

function ScrollToTop() {
  const { pathname } = useLocation()
  useEffect(() => {
    window.scrollTo({ top: 0 })
  }, [pathname])
  return null
}

/** Warm the heavy, lazily-loaded map chunk (MapLibre GL) in the background once
 * the app is idle, so it's already cached by the time a user opens a page with a
 * map — without adding its weight to the initial load. Skipped on data-saver. */
function usePrefetchMaps() {
  useEffect(() => {
    const conn = (navigator as { connection?: { saveData?: boolean } }).connection
    if (conn?.saveData) return
    const warm = () => {
      void import('./components/RouteMap')
      void import('./components/LocationMap')
    }
    const ric = (window as typeof window & { requestIdleCallback?: (cb: () => void) => number })
      .requestIdleCallback
    if (ric) {
      ric(warm)
    } else {
      const t = setTimeout(warm, 2500)
      return () => clearTimeout(t)
    }
  }, [])
}

export default function App() {
  usePrefetchMaps()
  return (
    <>
      <ScrollToTop />
      <Routes>
        <Route element={<Layout />}>
          <Route index element={<Navigate to="/events" replace />} />
          <Route path="/events" element={<EventsPage />} />
          <Route path="/events/:id" element={<EventDetailPage />} />
          <Route path="/groups/:id" element={<GroupDetailPage />} />
          <Route path="/rating" element={<RatingPage />} />
          <Route path="/contests" element={<ContestsListPage />} />
          <Route path="/contests/:id" element={<ContestDetailPage />} />
          <Route path="/users/:id" element={<PublicProfilePage />} />
          <Route path="/support" element={<SupportPage />} />

          {/* Auth */}
          <Route path="/login" element={<LoginPage />} />
          <Route path="/register" element={<RegisterPage />} />
          <Route path="/verify-email" element={<VerifyEmailPage />} />
          <Route path="/forgot-password" element={<ForgotPasswordPage />} />
          <Route path="/reset-password" element={<ResetPasswordPage />} />
          <Route path="/privacy-policy" element={<PrivacyPolicyPage />} />

          {/* Protected */}
          <Route element={<ProtectedRoute />}>
            <Route path="/recap/:year" element={<YearRecapPage />} />
            <Route path="/profile" element={<ProfilePage />} />
            <Route path="/lab/garmin" element={<WatchPilotPage key="garmin" />} />
            <Route path="/lab/watches" element={<WatchPilotPage key="watches" />} />
            <Route path="/lab/suunto" element={<WatchPilotPage key="suunto" provider="suunto" />} />
            <Route path="/lab/coros" element={<WatchPilotPage key="coros" provider="coros" />} />
            <Route path="/survey" element={<SurveyPage />} />
            <Route path="/support/tickets/:id" element={<SupportTicketPage />} />
          </Route>

          <Route path="*" element={<NotFoundPage />} />
        </Route>
      </Routes>
    </>
  )
}
