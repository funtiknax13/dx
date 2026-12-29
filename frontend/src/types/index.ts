// Domain types — mirror the backend API contract (base path /api/v1).
// Kept in one place so wiring real responses later is a matter of matching shapes.

export type Role = 'runner' | 'organizer' | 'admin'
export type Gender = 'male' | 'female'
export type FinishStatus = 'finished' | 'dnf'
export type ModerationStatus = 'pending' | 'approved' | 'rejected'
/** Self-reported at profile completion — "have you run a DX before signing
 * up?" Drives whether an inline guest-profile claim search is offered.
 * Only asked of accounts registered after this field shipped — every
 * pre-existing account defaults to 'multiple'. */
export type PriorExperience = 'never' | 'once' | 'multiple'
/** None = unlocked. 'anonymous' (not logged in), 'profile_incomplete'
 * (logged in, profile not 100% filled), 'profile_pending_review' (profile
 * complete, but a submitted edit — or the whole account, for a
 * fresh/backfilled registration — is still awaiting moderation, see
 * PendingProfileReview), or 'survey_required' (profile done, but the newbie
 * feedback survey still needs answering — only applies to runners who
 * self-reported never having run with us before) — see the community stats
 * gate. */
export type StatsLockReason =
  | 'anonymous'
  | 'profile_incomplete'
  | 'profile_pending_review'
  | 'survey_required'
  | null

export interface Tokens {
  access_token: string
  refresh_token: string
  token_type?: string
}

export interface User {
  id: number
  first_name: string
  last_name: string
  email: string
  role: Role
  city?: string | null
  city_id?: number | null
  gender?: Gender | null
  birthday?: string | null // ISO date
  phone?: string | null
  avatar_url?: string | null
  /** Post-moderation state of the avatar. While "pending" it's visible only to
   * the owner — everyone else sees the placeholder until a moderator approves. */
  avatar_review?: 'pending' | 'approved'
  /** "" = explicitly "not in a club" (still counts as answered), null/undefined = never answered. */
  running_club?: string | null
  prior_experience?: PriorExperience | null
  // Guardian contacts — required only for under-14 runners (private).
  parent_first_name?: string | null
  parent_last_name?: string | null
  parent_phone?: string | null
  rating?: number | null
  created_at?: string
  /** A staged, not-yet-moderated edit to this profile (see
   * ProfileEditRequest on the backend) — null when nothing's pending.
   * `changes` uses the same field names as the profile form, birthday as an
   * ISO date string. */
  pending_review?: { changes: Record<string, string | number | null>; created_at: string } | null
  /** True only for a fresh registration whose first name submission hasn't
   * been approved yet — first_name/last_name still hold a placeholder, not
   * real data. Also true again if that submission gets rejected, until the
   * runner resubmits. */
  needs_reentry?: boolean
}

/** Public profile — private fields (email, phone, birthday, city, gender) are omitted server-side. */
export interface PublicProfile {
  id: number
  first_name: string
  last_name: string
  avatar_url?: string | null
  is_guest: boolean
  /** Null for guest profiles — a guest was never registered, so it has no
   * meaningful "joined on" date. */
  registered_at?: string | null
  /** All stats fields are null together when `lock_reason` is set — the
   * viewer hasn't registered/completed their own profile yet, so they can't
   * see anyone else's stats (never applies to your own profile). */
  lock_reason: StatsLockReason
  missing_fields: string[]
  /** Count of finished attendances in groups that count toward the rating —
   * i.e. "full DX" (short/non-competitive groups like "P" are excluded). */
  rating: number | null
  finished_count: number | null
  first_run_date?: string | null
  /** All attendances (finished + DNF), including groups that don't count
   * toward rating — a DNF is still a run, just not a completed one. */
  total_runs_count: number | null
  full_dx_km: number | null
  km_this_month: number | null
  current_streak: number | null
  longest_streak: number | null
  achievements: Achievement[] | null
  // Not embedded here — paginated separately via usersApi.historyPage, since
  // an active runner's full history can run into the hundreds.
}

/** One configured "full DX count" milestone (e.g. 25, 50, 100...). Unreached
 * ones have reached=false and no date/event — kept in the list so a "next
 * up" teaser can be rendered without a second request. */
export interface Achievement {
  threshold: number
  reached: boolean
  /** New artwork opens for everyone once an athlete reaches its milestone. */
  artwork_revealed: boolean
  reached_at?: string | null
  event_id?: number | null
  event_title?: string | null
}

export interface ParticipationEntry {
  attendance_id: number
  event_id: number
  event_title: string
  group_id: number
  group_name: string
  location?: string | null
  date: string // ISO
  finish_status: FinishStatus
  distance_km?: number | null
  duration_seconds?: number | null
  pace_seconds_per_km?: number | null
  place?: number | null
  /** False when the runner hasn't submitted a result for this attendance yet. */
  has_result?: boolean
  /** Only set when has_result is true. 'pending' means it's already visible in
   * the group protocol's "в пути" bucket but can't be resubmitted until an
   * admin resolves it — see backend/app/api/results.py. */
  moderation_status?: ModerationStatus
}

export interface EventPhoto {
  id: number
  url: string
  thumbnail_url?: string | null
  caption?: string | null
}

export interface EventSummary {
  id: number
  title: string
  date: string // ISO
  description?: string | null
  cover_url?: string | null
  /** Server-computed (Cheboksary time, from the groups' start times). */
  is_past?: boolean
  location_summary?: string | null
  group_count?: number
  participant_count?: number
}

export interface EventDetail extends EventSummary {
  photos: EventPhoto[]
  groups: Group[]
}

/** One leg of a group's pace plan (see Group.pace_segments). `pace_to` null =
 * a single target pace; both set = a range / progression start→end. */
export interface PaceSegment {
  label: string
  distance_km?: number | null
  pace_from?: string | null
  pace_to?: string | null
}

export interface Group {
  id: number
  event_id: number
  name: string
  location?: string | null
  distance_code?: string | null
  pace_min?: string | null // e.g. "5:40" (legacy flat range; fallback)
  pace_max?: string | null // e.g. "5:30"
  /** Structured pace plan; when present it supersedes pace_min/pace_max. */
  pace_segments?: PaceSegment[] | null
  target_distance_km?: number | null
  elevation_difference_m?: number | null
  start_time?: string | null // ISO
  start_lat?: number | null
  start_lng?: number | null
  event_date?: string | null // ISO date, always the parent event's date
  has_route_gpx?: boolean
  /** Server-computed (Cheboksary time): signup closes, result entry opens. */
  has_started?: boolean
  signup_count?: number
  finisher_count?: number
}

export interface Signup {
  id: number
  group_id: number
  user_id: number
  created_at: string
}

export interface SignupGroupSummary {
  group_id: number
  group_name: string
}

/** Current user's signup state for a group. */
export interface GroupSignupState {
  signed_up: boolean
  signup_id?: number | null
  /** Set when signed up for a *different* group of this same event instead. */
  other_group?: SignupGroupSummary | null
}

/** Current user's standing in a group after it started — drives the
 * "Я бегал(а)" button on the group page. */
export interface GroupParticipation {
  status: 'none' | 'in_protocol' | 'pending' | 'approved' | 'rejected' | 'other_group'
  attendance_id?: number | null
  other_group_name?: string | null
}

/** Current user's signup state for an event as a whole (any of its groups). */
export interface EventSignupState {
  signed_up: boolean
  group_id?: number | null
  group_name?: string | null
}

/** One of the current user's upcoming signups, for the profile page. */
export interface MySignupEntry {
  signup_id: number
  group_id: number
  group_name: string
  location: string
  event_id: number
  event_title: string
  event_date: string // ISO date
  start_time?: string | null // ISO
}

/** Who's signed up (intent) for a group — shown only while the event is
 * still upcoming; once it's past, the protocol is what matters. */
export interface SignupRosterEntry {
  signup_id: number
  runner_id: number
  display_name: string
  avatar_url?: string | null
}

export interface SignupRoster {
  group_id: number
  count: number
  entries: SignupRosterEntry[]
}

export interface ProtocolRow {
  attendance_id: number
  place?: number | null
  runner_id?: number | null // null = unmatched (no account yet)
  runner_name: string
  avatar_url?: string | null
  /** Highest full-DX-count milestone this runner has reached, if any. */
  latest_achievement?: number | null
  finish_status: FinishStatus
  distance_km?: number | null
  duration_seconds?: number | null
  pace_seconds_per_km?: number | null
  /** Null when there's no Result yet at all. 'pending' means a result was
   * submitted but isn't admin-confirmed — time/distance may already be set
   * (see the group-target fallback in backend/app/services/result_validation_service.py)
   * but shouldn't be shown as an official number yet. */
  moderation_status?: ModerationStatus | null
}

export interface Protocol {
  group_id: number
  /** All group ids merged into this protocol (pace-subgroups sharing the
   * same distance_code) — just [group_id] when it has no family. */
  group_ids: number[]
  finishers: ProtocolRow[] // sorted by time ascending (server-side)
  pending: ProtocolRow[] // on the list, but no confirmed result yet
  dnf: ProtocolRow[]
}

export interface TrackPoint {
  lat: number
  lng: number
  ele?: number | null
}

export interface ElevationPoint {
  distance_km: number
  ele: number
}

export interface RouteMap {
  points: TrackPoint[]
  elevation: ElevationPoint[]
  distance_km?: number | null
  ascent_m?: number | null
  descent_m?: number | null
  bounds?: [[number, number], [number, number]] | null
}

export interface RatingEntry {
  rank: number
  user_id: number
  first_name: string
  last_name: string
  avatar_url?: string | null
  city?: string | null
  finished_count: number
  score: number
}

export type RatingPeriod = 'all' | 'year' | 'month'

export type RatingGender = 'all' | 'male' | 'female'

export type LeaderboardMetric = 'dx' | 'km' | 'streak'

/** Informational top by count of full DX, by km (calendar-period windowed,
 * unlike RatingEntry's rolling window), or by current consecutive-attendance
 * streak (period-agnostic) — not the community rating. */
export interface LeaderboardEntry {
  rank: number
  user_id: number
  first_name: string
  last_name: string
  avatar_url?: string | null
  value: number
}

// ---- Request payloads ----

export interface RegisterPayload {
  first_name: string
  last_name: string
  email: string
  password: string
  accept_privacy_policy: boolean
  captcha_token?: string
}

export interface LoginPayload {
  email: string
  password: string
  captcha_token?: string
}

export interface UpdateProfilePayload {
  first_name?: string
  last_name?: string
  city?: string | null
  city_id?: number | null
  gender?: Gender | null
  birthday?: string | null
  phone?: string | null
  running_club?: string | null
  parent_first_name?: string | null
  parent_last_name?: string | null
  parent_phone?: string | null
}

export interface ChangePasswordPayload {
  current_password: string
  new_password: string
}

export interface Paginated<T> {
  items: T[]
  total: number
  page?: number
  page_size?: number
}

/** A guest profile auto-created from CSV import when no email matched a
 * registered account. Can be claimed by a real user ("this is me"). */
export interface GuestProfile {
  id: number
  first_name: string
  last_name: string
  avatar_url?: string | null
}

export type ClaimStatus = 'pending' | 'approved' | 'rejected'

export interface GuestClaim {
  id: number
  guest_user_id: number
  claimant_user_id: number
  status: ClaimStatus
  created_at: string
  decided_at?: string | null
  guest: GuestProfile
}

export interface SurveyQuestion {
  id: number
  position: number
  prompt: string
  question_type: string
  required: boolean
}

export interface Survey {
  id: number
  title: string
  description?: string | null
  questions: SurveyQuestion[]
}

export type TicketStatus = 'open' | 'closed'

export interface SupportTicketSummary {
  id: number
  status: TicketStatus
  created_at: string
  preview: string
  has_unread: boolean
}

export interface SupportMessage {
  id: number
  is_staff: boolean
  body: string
  created_at: string
}

export interface SupportTicketDetail {
  id: number
  status: TicketStatus
  created_at: string
  messages: SupportMessage[]
}

// --- Contests -----------------------------------------------------

export type ContestFieldType =
  | 'text'
  | 'long_text'
  | 'number'
  | 'url'
  | 'image'
  | 'gpx'
  | 'multi_select'

/** draft is never seen by the frontend (an unpublished contest 404s) —
 * listed for completeness, matching the backend's contest_phase values. */
export type ContestPhase =
  | 'draft'
  | 'upcoming'
  | 'submissions_open'
  | 'submissions_closed'
  | 'voting_open'
  | 'voting_closed'

export interface ContestField {
  id: number
  position: number
  label: string
  description: string | null
  field_type: ContestFieldType
  required: boolean
  visible_to_voters: boolean
  // Only meaningful for field_type === 'multi_select'.
  options: string[] | null
}

export interface ContestSummary {
  id: number
  title: string
  cover_image: string | null
  phase: ContestPhase
  submissions_open_at: string | null
  submissions_close_at: string | null
  voting_open_at: string | null
  voting_close_at: string | null
}

export interface ContestDetail {
  id: number
  title: string
  description: string | null
  cover_image: string | null
  phase: ContestPhase
  submissions_open_at: string | null
  submissions_close_at: string | null
  voting_open_at: string | null
  voting_close_at: string | null
  votes_visible_live: boolean
  results_published: boolean
  // null = unlimited — lets the UI show/hide "add another entry".
  max_entries_per_runner: number | null
  // null while the phase is still "upcoming" — a pure teaser, see backend.
  fields: ContestField[] | null
  lock_reason: StatsLockReason
  missing_fields: string[]
}

export interface ContestEntryValue {
  field_id: number
  value: string | null
}

export type ContestEntryStatus = 'pending' | 'approved' | 'rejected'

export interface MyContestEntry {
  id: number
  status: ContestEntryStatus
  rejection_reason: string | null
  submitted_at: string
  placement: number | null
  values: ContestEntryValue[]
}

export interface PublicContestEntry {
  id: number
  runner_id: number
  runner_name: string
  avatar: string | null
  placement: number | null
  vote_count: number | null
  values: ContestEntryValue[]
}

export interface ContestEntriesResponse {
  entries: PublicContestEntry[]
  votes_visible: boolean
  my_vote_entry_id: number | null
  statistics: { participants: number; entries: number; voters: number } | null
}
