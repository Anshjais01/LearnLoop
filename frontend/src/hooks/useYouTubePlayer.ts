import { useCallback, useEffect, useRef, useState } from 'react';

interface YTPlayerInstance {
  destroy: () => void;
  playVideo: () => void;
  pauseVideo: () => void;
  seekTo: (seconds: number, allowSeekAhead?: boolean) => void;
  getCurrentTime: () => number;
  getDuration: () => number;
  getPlaybackRate: () => number;
  setPlaybackRate: (rate: number) => void;
  isMuted: () => boolean;
  getPlayerState: () => number;
}

interface YTNamespace {
  Player: new (
    element: HTMLElement | string,
    options: {
      videoId: string;
      width?: string | number;
      height?: string | number;
      playerVars?: Record<string, string | number>;
      events?: {
        onReady?: (event: { target: YTPlayerInstance }) => void;
        onStateChange?: (event: { target: YTPlayerInstance; data: number }) => void;
        onPlaybackRateChange?: (event: { target: YTPlayerInstance; data: number }) => void;
        onError?: (event: { data: number }) => void;
      };
    },
  ) => YTPlayerInstance;
  PlayerState: {
    UNSTARTED: number;
    ENDED: number;
    PLAYING: number;
    PAUSED: number;
    BUFFERING: number;
    CUED: number;
  };
}

declare global {
  interface Window {
    YT?: YTNamespace;
    onYouTubeIframeAPIReady?: () => void;
  }
}

let ytApiPromise: Promise<YTNamespace> | null = null;

function loadYouTubeIframeApi(): Promise<YTNamespace> {
  if (typeof window === 'undefined') {
    return Promise.reject(new Error('YouTube API requires a browser window'));
  }
  if (window.YT?.Player) {
    return Promise.resolve(window.YT);
  }
  if (!ytApiPromise) {
    ytApiPromise = new Promise<YTNamespace>((resolve, reject) => {
      const existing = document.querySelector('script[src="https://www.youtube.com/iframe_api"]');
      const prevCallback = window.onYouTubeIframeAPIReady;
      window.onYouTubeIframeAPIReady = () => {
        prevCallback?.();
        if (window.YT?.Player) {
          resolve(window.YT);
        } else {
          reject(new Error('YouTube IFrame API loaded without Player constructor'));
        }
      };
      if (!existing) {
        const script = document.createElement('script');
        script.src = 'https://www.youtube.com/iframe_api';
        script.async = true;
        script.onerror = () => {
          ytApiPromise = null;
          reject(new Error('Failed to load YouTube IFrame API'));
        };
        document.head.appendChild(script);
      }
    });
  }
  return ytApiPromise;
}

export interface UseYouTubePlayerOptions {
  videoId: string;
  startSeconds: number;
  endSeconds: number;
  playbackRate?: number;
  onLessonEnd?: () => void;
  onTick?: (state: {
    currentTime: number;
    playbackRate: number;
    isPlaying: boolean;
    isMuted: boolean;
    isVisible: boolean;
  }) => void;
}

export function useYouTubePlayer({
  videoId,
  startSeconds,
  endSeconds,
  playbackRate = 1,
  onLessonEnd,
  onTick,
}: UseYouTubePlayerOptions) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const playerRef = useRef<YTPlayerInstance | null>(null);
  const endedFiredRef = useRef(false);
  const onLessonEndRef = useRef(onLessonEnd);
  const onTickRef = useRef(onTick);

  const [ready, setReady] = useState(false);
  const [isPlaying, setIsPlaying] = useState(false);
  const [currentTime, setCurrentTime] = useState(startSeconds);
  const [errorCode, setErrorCode] = useState<number | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  onLessonEndRef.current = onLessonEnd;
  onTickRef.current = onTick;

  useEffect(() => {
    endedFiredRef.current = false;
    setCurrentTime(startSeconds);
  }, [videoId, startSeconds, endSeconds]);

  useEffect(() => {
    let cancelled = false;
    const host = containerRef.current;
    if (!host || !videoId) return;

    setReady(false);
    setErrorCode(null);
    setLoadError(null);

    loadYouTubeIframeApi()
      .then((YT) => {
        if (cancelled || !containerRef.current) return;
        const player = new YT.Player(containerRef.current, {
          videoId,
          width: '100%',
          height: '100%',
          playerVars: {
            start: Math.max(0, Math.floor(startSeconds)),
            rel: 0,
            modestbranding: 1,
            playsinline: 1,
          },
          events: {
            onReady: (ev) => {
              if (cancelled) return;
              playerRef.current = ev.target;
              if (playbackRate !== 1) {
                ev.target.setPlaybackRate(playbackRate);
              }
              setReady(true);
            },
            onStateChange: (ev) => {
              if (cancelled) return;
              const playing = ev.data === YT.PlayerState.PLAYING;
              setIsPlaying(playing);
              if (ev.data === YT.PlayerState.ENDED && !endedFiredRef.current) {
                endedFiredRef.current = true;
                onLessonEndRef.current?.();
              }
            },
            onError: (ev) => {
              if (!cancelled) setErrorCode(ev.data);
            },
          },
        });
        playerRef.current = player;
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setLoadError(err instanceof Error ? err.message : 'Unable to load video player.');
        }
      });

    return () => {
      cancelled = true;
      setReady(false);
      setIsPlaying(false);
      try {
        playerRef.current?.destroy();
      } catch {
        // Ignore teardown race from iframe unmount.
      }
      playerRef.current = null;
    };
  }, [videoId, startSeconds, playbackRate]);

  useEffect(() => {
    if (!ready) return;
    const interval = window.setInterval(() => {
      const p = playerRef.current;
      if (!p) return;
      const t = p.getCurrentTime?.() ?? 0;
      const state = p.getPlayerState?.();
      const playing = state === 1;
      const muted = p.isMuted?.() ?? false;
      const rate = p.getPlaybackRate?.() ?? 1;
      const visible = document.visibilityState === 'visible';
      const wholeSec = Math.floor(t);
      setCurrentTime((prev) => (prev === wholeSec ? prev : wholeSec));

      onTickRef.current?.({
        currentTime: t,
        playbackRate: rate,
        isPlaying: playing,
        isMuted: muted,
        isVisible: visible,
      });

      if (endSeconds > startSeconds && t >= endSeconds && !endedFiredRef.current) {
        endedFiredRef.current = true;
        p.pauseVideo?.();
        onLessonEndRef.current?.();
      }
    }, 1000);

    return () => window.clearInterval(interval);
  }, [ready, startSeconds, endSeconds]);

  const seekTo = useCallback((seconds: number) => {
    const safe = Math.max(0, seconds);
    endedFiredRef.current = false;
    setCurrentTime(safe);
    playerRef.current?.seekTo(safe, true);
  }, []);

  const togglePlay = useCallback(() => {
    const p = playerRef.current;
    if (!p) return;
    if (p.getPlayerState?.() === 1) p.pauseVideo();
    else p.playVideo();
  }, []);

  return {
    containerRef,
    ready,
    isPlaying,
    currentTime,
    errorCode,
    loadError,
    seekTo,
    togglePlay,
  };
}
