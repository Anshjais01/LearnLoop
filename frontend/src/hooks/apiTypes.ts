import type { ThemeMode } from '@/types';

export type CourseSourceType = 'video' | 'playlist';
export type CourseStatus =
  | 'pending'
  | 'processing'
  | 'ready'
  | 'needs_transcript'
  | 'failed'
  | 'archived';
export type TranscriptSource =
  | 'official_api'
  | 'upload_srt'
  | 'upload_vtt'
  | 'upload_text'
  | 'manual_paste'
  | 'unofficial';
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
export type ScheduleStatus = 'active' | 'superseded' | 'completed';
export type ScheduleDayStatus = 'pending' | 'in_progress' | 'completed' | 'skipped';
export type ScheduleItemType = 'topic' | 'subtopic_part' | 'lesson' | 'review';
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
export type QuestionType = 'multiple_choice' | 'true_false' | 'short_answer';
export type AssistantRole = 'user' | 'assistant' | 'system';

export interface UserPreferencesDTO {
  id: string;
  user_id: string;
  timezone: string;
  daily_goal_minutes: number;
  weekly_goal_days: number;
  schedule_tolerance_pct: number;
  preferred_study_days: number[];
  theme: ThemeMode;
  playback_rate_default: number;
  auto_generate_notes: boolean;
  auto_generate_quizzes: boolean;
  reminder_enabled: boolean;
  reminder_time_local: string | null;
  created_at: string;
  updated_at: string;
}

export interface UserDTO {
  id: string;
  email: string;
  display_name: string;
  is_active: boolean;
  is_verified: boolean;
  last_login_at: string | null;
  preferences: UserPreferencesDTO | null;
  created_at: string;
  updated_at: string;
}

export interface AuthTokenResponseDTO {
  access_token: string;
  token_type: string;
  expires_at: string;
  user: UserDTO;
}

export interface VideoDTO {
  id: string;
  user_id: string;
  youtube_video_id: string;
  source_url: string;
  title: string;
  description: string | null;
  channel_title: string | null;
  thumbnail_url: string | null;
  duration_seconds: number;
  published_at: string | null;
  chapters: Array<{ title?: string; start_seconds?: number; end_seconds?: number | null }>;
  created_at: string;
  updated_at: string;
}

export interface CourseVideoDTO {
  id: string;
  course_id: string;
  video_id: string;
  position: number;
  video: VideoDTO | null;
  created_at: string;
  updated_at: string;
}

export interface LessonDTO {
  id: string;
  user_id: string;
  course_id: string;
  video_id: string;
  topic_id: string;
  subtopic_id: string | null;
  title: string;
  order_index: number;
  start_seconds: number;
  end_seconds: number;
  duration_seconds: number;
  part_label: string | null;
  watch_coverage_pct: number;
  is_completed: boolean;
  created_at: string;
  updated_at: string;
}

export interface SubtopicDTO {
  id: string;
  user_id: string;
  course_id: string;
  topic_id: string;
  video_id: string;
  title: string;
  summary: string | null;
  order_index: number;
  start_seconds: number;
  end_seconds: number;
  duration_seconds: number;
  created_at: string;
  updated_at: string;
}

export interface TopicDTO {
  id: string;
  user_id: string;
  course_id: string;
  video_id: string;
  title: string;
  summary: string | null;
  order_index: number;
  start_seconds: number;
  end_seconds: number;
  duration_seconds: number;
  prerequisite_topic_ids: string[];
  key_terms: string[];
  learning_objectives: string[];
  prompt_version: string | null;
  is_completed: boolean;
  subtopics: SubtopicDTO[];
  lessons: LessonDTO[];
  created_at: string;
  updated_at: string;
}

export interface CourseDTO {
  id: string;
  user_id: string;
  playlist_id: string | null;
  source_type: CourseSourceType;
  source_url: string;
  title: string;
  description: string | null;
  thumbnail_url: string | null;
  channel_title: string | null;
  status: CourseStatus;
  total_duration_seconds: number;
  daily_target_minutes: number;
  error_message: string | null;
  created_at: string;
  updated_at: string;
}

export interface JobProviderEventDTO {
  from_provider?: string;
  to_provider?: string;
  reason?: string;
  message?: string;
  at?: string;
}

export interface JobCheckpointDTO extends Record<string, unknown> {
  analysis_mode?: string;
  start_time_seconds?: number;
  playlist_total_count?: number;
  playlist_completed_count?: number;
  completed_video_ids?: string[];
  playlist_order?: string[];
  active_provider?: string | null;
  provider_used?: string | null;
  model_used?: string | null;
  used_fallback?: boolean;
  current_topic_index?: number;
  current_lesson_index?: number;
  completed_topics?: string[];
  completed_lessons?: string[];
  pending_units?: string[];
  provider_by_unit?: Record<string, string>;
  provider_events?: JobProviderEventDTO[];
  last_failure_reason?: string | null;
  last_successful_checkpoint?: string | null;
  transcript_extraction?: Record<string, TranscriptExtractionInfo>;
}

export interface ProcessingJobDTO {
  id: string;
  user_id: string;
  course_id: string;
  stage: JobStage;
  status: JobStatus;
  progress_pct: number;
  message: string | null;
  error_code: string | null;
  error_detail: string | null;
  attempts: number;
  cache_key: string | null;
  checkpoint?: JobCheckpointDTO | null;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface CourseDetailDTO extends CourseDTO {
  start_time_seconds?: number;
  videos: CourseVideoDTO[];
  topics?: TopicDTO[];
  jobs?: ProcessingJobDTO[];
}

export interface CoursePreviewVideoDTO {
  youtube_video_id: string;
  title: string;
  duration_seconds: number;
  thumbnail_url?: string | null;
  position?: number;
}

export interface CoursePreviewDTO {
  kind: CourseSourceType;
  canonical_url: string;
  youtube_id: string;
  title: string;
  description: string | null;
  channel_title: string | null;
  published_at?: string | null;
  duration_seconds?: number;
  video_count?: number;
  videos?: CoursePreviewVideoDTO[];
  thumbnail_url: string | null;
  chapter_count?: number;
  duplicate_course_id: string | null;
}

export interface CourseCreateResponseDTO {
  course: CourseDTO;
  job?: ProcessingJobDTO | null;
  deduplicated: boolean;
}

export interface TranscriptDTO {
  id: string;
  user_id: string;
  video_id: string;
  source: TranscriptSource;
  language: string;
  has_timestamps: boolean;
  content_hash: string;
  raw_text: string;
  segments: Array<{ index?: number; text?: string; start_seconds?: number | null; end_seconds?: number | null }>;
  word_count: number;
  created_at: string;
  updated_at: string;
}

export interface TranscriptUploadResponseDTO {
  transcript: TranscriptDTO;
  job: ProcessingJobDTO;
}

export interface ScheduleDayItemDTO {
  id: string;
  schedule_day_id: string;
  topic_id: string;
  subtopic_id: string | null;
  lesson_id: string | null;
  item_type: ScheduleItemType;
  title: string;
  part_label: string | null;
  order_index: number;
  start_seconds: number;
  end_seconds: number;
  duration_seconds: number;
  is_completed: boolean;
  is_pinned: boolean;
  created_at: string;
  updated_at: string;
}

export interface ScheduleDayDTO {
  id: string;
  schedule_id: string;
  day_number: number;
  scheduled_date: string | null;
  title: string;
  total_duration_seconds: number;
  is_overflow: boolean;
  overflow_seconds: number;
  reason_code: string | null;
  explanation: string | null;
  status: ScheduleDayStatus;
  completed_at: string | null;
  items: ScheduleDayItemDTO[];
  created_at: string;
  updated_at: string;
}

export interface StudyScheduleDTO {
  id: string;
  user_id: string;
  course_id: string;
  version: number;
  status: ScheduleStatus;
  target_daily_minutes: number;
  tolerance_pct: number;
  start_date: string | null;
  total_days: number;
  total_duration_seconds: number;
  algorithm_version: string;
  days: ScheduleDayDTO[];
  created_at: string;
  updated_at: string;
}

export interface NoteDTO {
  id: string;
  user_id: string;
  course_id: string;
  video_id: string | null;
  topic_id: string | null;
  lesson_id: string | null;
  title: string;
  content_markdown: string;
  key_terms: string[];
  timestamp_seconds: number | null;
  is_ai_generated: boolean;
  is_pinned: boolean;
  created_at: string;
  updated_at: string;
}

export interface QuizQuestionDTO {
  id: string;
  quiz_id: string;
  order_index: number;
  question_type: QuestionType;
  prompt: string;
  options: string[];
  correct_answer?: string;
  explanation?: string;
  evidence_quote?: string | null;
  evidence_timestamp_seconds?: number | null;
  created_at: string;
  updated_at: string;
}

export interface QuizDTO {
  id: string;
  user_id: string;
  course_id: string;
  topic_id: string | null;
  lesson_id: string | null;
  title: string;
  description: string | null;
  difficulty: string;
  is_ai_generated: boolean;
  prompt_version: string | null;
  questions: QuizQuestionDTO[];
  created_at: string;
  updated_at: string;
}

export interface QuizAttemptDTO {
  id: string;
  user_id: string;
  quiz_id: string;
  answers: Record<string, string>;
  correct_count: number;
  total_questions: number;
  score_pct: number;
  completed_at: string;
}

export interface QuizSubmitResponseDTO {
  attempt: QuizAttemptDTO;
  feedback?: Array<{
    question_id: string;
    is_correct: boolean;
    correct_answer: string;
    explanation: string;
    evidence_quote: string | null;
    evidence_timestamp_seconds: number | null;
  }>;
}

export interface VideoWatchProgressDTO {
  id: string;
  user_id: string;
  video_id: string;
  last_position_seconds: number;
  unique_watched_seconds: number;
  merged_intervals: number[][];
  coverage_pct: number;
  is_completed: boolean;
  last_watched_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface DailyLearningSessionDTO {
  id: string;
  user_id: string;
  local_date: string;
  timezone_at_event: string;
  unique_watched_seconds: number;
  goal_minutes: number;
  goal_met: boolean;
  lessons_completed: number;
  quizzes_completed: number;
  freeze_used: boolean;
  created_at: string;
  updated_at: string;
}

export interface StreakFreezeDTO {
  id: string;
  user_id: string;
  local_date: string;
  reason: string;
  notice_text: string | null;
  created_at: string;
}

export interface StreakSummaryDTO {
  current_streak: number;
  longest_streak: number;
  total_learning_days: number;
  today_local_date: string;
  today_watched_minutes: number;
  daily_goal_minutes: number;
  today_goal_met: boolean;
  weekly_days_completed: number;
  weekly_goal_days: number;
  last_completed_date: string | null;
  freeze_available: boolean;
  recent_freezes: StreakFreezeDTO[];
  heatmap_days: DailyLearningSessionDTO[];
}

export interface AssistantCitationDTO {
  label: string;
  timestamp_seconds: number;
  quote?: string | null;
  source_type?: string;
}

export interface AssistantMessageDTO {
  id: string;
  conversation_id: string;
  role: AssistantRole;
  content: string;
  citations: AssistantCitationDTO[];
  token_usage?: Record<string, number>;
  created_at: string;
}

export interface AssistantConversationDTO {
  id: string;
  user_id: string;
  course_id: string;
  topic_id: string | null;
  lesson_id: string | null;
  title: string;
  messages: AssistantMessageDTO[];
  created_at: string;
  updated_at: string;
}

export interface DailyMinutesPointDTO {
  local_date: string;
  watched_minutes: number;
  goal_minutes: number;
  goal_met: boolean;
}

export interface CourseProgressSummaryDTO {
  course_id: string;
  title: string;
  total_duration_seconds: number;
  watched_seconds: number;
  completion_pct: number;
  lessons_completed: number;
  lessons_total: number;
  average_quiz_score_pct: number | null;
}

export interface AnalyticsSummaryDTO {
  total_courses: number;
  active_courses: number;
  completed_courses: number;
  total_unique_watched_minutes: number;
  total_lessons_completed: number;
  total_quizzes_attempted: number;
  average_quiz_score_pct: number | null;
  current_streak: number;
  longest_streak: number;
  total_learning_days: number;
  weekly_goal_days: number;
  weekly_days_completed: number;
  topics_mastered?: number;
  daily_trend: DailyMinutesPointDTO[];
  courses: CourseProgressSummaryDTO[];
}

export interface HealthConfigDTO {
  app_name: string;
  environment: string;
  database?: string;
  database_dialect: string;
  integrations: {
    llm_provider?: 'gemini' | 'claude';
    llm_configured?: boolean;
    gemini_configured?: boolean;
    gemini_model?: string;
    anthropic_configured: boolean;
    anthropic_model?: string;
    youtube_configured: boolean;
    unofficial_transcripts_enabled: boolean;
  };
  rate_limit_backend: string;
}
