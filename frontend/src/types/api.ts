export type ThemeMode = 'light' | 'dark' | 'system';

export type CourseStatus =
  | 'pending'
  | 'processing'
  | 'ready'
  | 'needs_transcript'
  | 'failed'
  | 'archived';

export type TranscriptStatus =
  | 'TRANSCRIPT_AVAILABLE'
  | 'CAPTIONS_DISABLED'
  | 'CAPTIONS_UNAVAILABLE'
  | 'VIDEO_UNAVAILABLE'
  | 'GEO_RESTRICTED'
  | 'BOT_CHECK'
  | 'IP_BLOCKED'
  | 'PROVIDER_UNAVAILABLE'
  | 'RATE_LIMITED'
  | 'NETWORK_ERROR'
  | 'UNSUPPORTED_VIDEO';

export interface TranscriptExtractionInfo {
  code?: string;
  status?: TranscriptStatus | string;
  category?: string;
  message?: string;
  user_message?: string;
  providers_tried?: string[];
  routed_to?: string;
}

export type JobStage =
  | 'queued'
  | 'fetching_metadata'
  | 'fetching_transcript'
  | 'analyzing_video'
  | 'segmenting'
  | 'outlining'
  | 'reconciling'
  | 'validating'
  | 'generating_notes'
  | 'generating_quizzes'
  | 'scheduling'
  | 'completed'
  | 'failed';

export type JobStatus = 'queued' | 'running' | 'paused' | 'completed' | 'failed' | 'cancelled';

export type SourceType = 'video' | 'playlist';

export type QuizQuestionType = 'mcq' | 'short_answer' | 'recall';

export type MessageRole = 'user' | 'assistant' | 'system';

export interface User {
  id: string;
  email: string;
  display_name: string;
  email_verified: boolean;
  timezone: string;
  avatar_url: string | null;
  created_at: string;
  updated_at: string;
}

export interface Preferences {
  user_id: string;
  daily_target_minutes: number;
  daily_goal_minutes: number;
  weekly_target_minutes: number;
  preferred_days: number[];
  timezone: string;
  playback_rate_default: number;
  auto_advance: boolean;
  quiz_after_lesson: boolean;
  email_reminders: boolean;
  reminder_time_local: string | null;
  theme: ThemeMode;
  reduce_motion: boolean;
  updated_at: string;
}

export interface Video {
  id: string;
  youtube_video_id: string;
  url: string;
  title: string;
  channel_title: string;
  description: string | null;
  thumbnail_url: string | null;
  duration_seconds: number;
  published_at: string | null;
  language: string | null;
  has_transcript: boolean;
  has_timestamps: boolean;
  transcript_source: string | null;
  created_at: string;
}

export interface Subtopic {
  id: string;
  topic_id: string;
  order_index: number;
  title: string;
  summary: string | null;
  start_seconds: number;
  end_seconds: number;
  duration_seconds: number;
}

export interface Topic {
  id: string;
  course_id: string;
  video_id: string;
  order_index: number;
  title: string;
  summary: string | null;
  start_seconds: number;
  end_seconds: number;
  duration_seconds: number;
  difficulty: 'intro' | 'core' | 'deep' | null;
  prerequisite_topic_ids: string[];
  subtopics: Subtopic[];
  is_completed: boolean;
  watched_seconds: number;
}

export interface Lesson {
  id: string;
  course_id: string;
  video_id: string;
  topic_id: string;
  subtopic_id: string | null;
  title: string;
  summary: string | null;
  start_seconds: number;
  end_seconds: number;
  duration_seconds: number;
  part_number: number | null;
  total_parts: number | null;
  part_label: string | null;
  youtube_video_id: string;
  watched_seconds: number;
  unique_coverage_ratio: number;
  is_completed: boolean;
  completed_at: string | null;
  notes_count: number;
  quiz_id: string | null;
}

export interface Course {
  id: string;
  user_id: string;
  title: string;
  description: string | null;
  source_type: SourceType;
  source_url: string;
  youtube_id: string;
  thumbnail_url: string | null;
  channel_title: string | null;
  total_duration_seconds: number;
  video_count: number;
  topic_count: number;
  lesson_count: number;
  completed_lessons_count: number;
  progress_ratio: number;
  status: CourseStatus;
  error_message: string | null;
  last_studied_at: string | null;
  created_at: string;
  updated_at: string;
  videos?: Video[];
  topics?: Topic[];
}

export interface ScheduleDayItem {
  id: string;
  schedule_day_id: string;
  lesson_id: string;
  topic_id: string;
  video_id: string;
  order_index: number;
  title: string;
  topic_title: string;
  start_seconds: number;
  end_seconds: number;
  duration_seconds: number;
  part_label: string | null;
  reason_code: string | null;
  reason_text: string | null;
  is_completed: boolean;
  unique_coverage_ratio: number;
}

export interface ScheduleDay {
  id: string;
  schedule_id: string;
  day_number: number;
  scheduled_date: string | null;
  title: string;
  summary: string | null;
  total_duration_seconds: number;
  target_duration_seconds: number;
  overflow_seconds: number;
  overflow_note: string | null;
  is_completed: boolean;
  is_today: boolean;
  items: ScheduleDayItem[];
}

export interface Schedule {
  id: string;
  course_id: string;
  user_id: string;
  daily_target_minutes: number;
  overflow_tolerance_ratio: number;
  total_days: number;
  completed_days: number;
  total_duration_seconds: number;
  algorithm_version: string;
  notes: string | null;
  created_at: string;
  updated_at: string;
  days: ScheduleDay[];
}

export interface ProcessingJob {
  id: string;
  course_id: string;
  user_id: string;
  status: JobStatus;
  stage: JobStage;
  progress_pct: number;
  message: string | null;
  error_code: string | null;
  error_detail: string | null;
  attempts: number;
  checkpoint?:
    | (Record<string, unknown> & {
        transcript_extraction?: Record<string, TranscriptExtractionInfo>;
      })
    | null;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface WatchInterval {
  start_seconds: number;
  end_seconds: number;
}

export interface WatchProgress {
  video_id: string;
  lesson_id: string | null;
  unique_watched_seconds: number;
  duration_seconds: number;
  coverage_ratio: number;
  last_position_seconds: number;
  is_completed: boolean;
  completed_at: string | null;
  intervals: WatchInterval[];
  updated_at: string;
}

export interface StreakDayCell {
  local_date: string;
  watched_minutes: number;
  goal_minutes: number;
  level: 0 | 1 | 2 | 3 | 4;
  met_goal: boolean;
  freeze_used: boolean;
  is_today: boolean;
}

export interface StreakSummary {
  current_streak: number;
  longest_streak: number;
  total_learning_days: number;
  today_minutes: number;
  daily_goal_minutes: number;
  today_goal_met: boolean;
  weekly_minutes: number;
  weekly_target_minutes: number;
  freeze_available: boolean;
  freeze_used_in_last_7_days: boolean;
  freeze_notice: string | null;
  timezone: string;
  heatmap: StreakDayCell[];
}

export interface NoteKeyTerm {
  term: string;
  definition: string;
  timestamp_seconds: number | null;
}

export interface Note {
  id: string;
  user_id: string;
  course_id: string;
  lesson_id: string | null;
  video_id: string;
  title: string | null;
  content: string;
  key_terms: NoteKeyTerm[];
  timestamp_seconds: number | null;
  source: 'ai' | 'user';
  created_at: string;
  updated_at: string;
}

export interface QuizQuestion {
  id: string;
  quiz_id: string;
  order_index: number;
  question_type: QuizQuestionType;
  prompt: string;
  options: string[] | null;
  correct_option_index: number | null;
  sample_answer: string | null;
  explanation: string | null;
  evidence_quote: string | null;
  evidence_timestamp_seconds: number | null;
}

export interface Quiz {
  id: string;
  course_id: string;
  lesson_id: string;
  title: string;
  description: string | null;
  question_count: number;
  questions: QuizQuestion[];
  best_score_percent: number | null;
  attempts_count: number;
  created_at: string;
}

export interface QuizQuestionResult {
  question_id: string;
  selected_option_index: number | null;
  answer_text: string | null;
  is_correct: boolean;
  feedback: string;
  evidence_quote: string | null;
  evidence_timestamp_seconds: number | null;
}

export interface QuizAttempt {
  id: string;
  quiz_id: string;
  user_id: string;
  score_percent: number;
  correct_count: number;
  total_count: number;
  results: QuizQuestionResult[];
  completed_at: string;
}

export interface AssistantCitation {
  label: string;
  timestamp_seconds: number;
  quote: string | null;
}

export interface AssistantMessage {
  id: string;
  conversation_id: string;
  role: MessageRole;
  content: string;
  citations: AssistantCitation[];
  grounded: boolean;
  created_at: string;
}

export interface AssistantConversation {
  id: string;
  user_id: string;
  course_id: string;
  lesson_id: string | null;
  title: string;
  created_at: string;
  updated_at: string;
  messages: AssistantMessage[];
}

export interface AnalyticsDailyPoint {
  local_date: string;
  minutes_watched: number;
  lessons_completed: number;
  quizzes_taken: number;
}

export interface AnalyticsSummary {
  total_minutes_watched: number;
  total_lessons_completed: number;
  total_courses_active: number;
  total_courses_completed: number;
  average_daily_minutes: number;
  average_quiz_score_percent: number | null;
  completion_consistency_percent: number;
  current_streak: number;
  longest_streak: number;
  daily_series: AnalyticsDailyPoint[];
}

export interface ApiErrorBody {
  code: string;
  message: string;
  details?: Record<string, unknown>;
}

export interface ApiErrorEnvelope {
  error?: ApiErrorBody;
  code?: string;
  message?: string;
  details?: Record<string, unknown>;
}
