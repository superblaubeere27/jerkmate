/**
 * Thin controller around a single `<audio>` element.
 *
 * It centralizes all playback mechanics: play/pause toggling, seeking, and
 * "play this segment and then stop" which is the core interaction of the app
 * (hovering a word plays the aligned audio snippet for that word).
 *
 * The component stays responsible for UI state (current time display, play
 * indicator) and reacts to the element's native events; this class owns the
 * imperative playback behaviour.
 */

/** How early (in seconds) a segment stop fires relative to the segment end. */
const STOP_EARLY_EPSILON_SEC = 0.03;

export class AudioPlayer {
  readonly element: HTMLAudioElement;

  private stopAt: number | null = null;
  private stopTimer: ReturnType<typeof setTimeout> | null = null;

  constructor(element: HTMLAudioElement) {
    this.element = element;
  }

  /** Current playback position in seconds. */
  get currentTime(): number {
    return this.element.currentTime;
  }

  /** Total duration in seconds, or 0 when not yet known. */
  get duration(): number {
    return Number.isFinite(this.element.duration) ? this.element.duration : 0;
  }

  /** Toggle play/pause, cancelling any pending auto-stop. */
  togglePlayback(): void {
    if (this.element.paused) {
      this.cancelStop();
      void this.element.play().catch(() => {
        // The browser interaction policy may block programmatic playback.
      });
    } else {
      this.element.pause();
      this.cancelStop();
    }
  }

  /** Jump to an absolute time, clamped to the valid range. */
  seekTo(value: number): void {
    if (!Number.isFinite(value)) return;
    const clamped = Math.max(0, Math.min(this.duration || value, value));
    this.element.currentTime = clamped;
    this.cancelStop();
  }

  /**
   * Play the segment `[start, end)` and automatically pause near the end.
   * If the current position is well before `start`, seek there first.
   */
  playSegment(start: number, end: number): void {
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return;

    const now = this.element.currentTime;
    const playFrom = now > start || start - now > 5 ? start : now;
    if (playFrom === start) this.element.currentTime = start;

    const stopTarget = Math.max(playFrom + 0.04, end - STOP_EARLY_EPSILON_SEC);
    this.scheduleStop(stopTarget);

    void this.element.play().catch(() => {
      // The browser interaction policy may block programmatic playback.
    });
  }

  /**
   * React to the element's `timeupdate` event. Re-checks the auto-stop target
   * so playback reliably halts even if a timer callback fired slightly early.
   */
  handleTimeUpdate(): void {
    if (this.stopAt !== null && this.element.currentTime >= this.stopAt - 0.005) {
      this.element.pause();
      this.cancelStop();
    }
  }

  /** Pause immediately and clear any pending auto-stop. */
  stopNow(): void {
    this.element.pause();
    this.cancelStop();
  }

  private scheduleStop(targetSec: number): void {
    this.cancelStop();
    this.stopAt = targetSec;
    const ms = Math.max(10, (targetSec - this.element.currentTime) * 1000);
    this.stopTimer = setTimeout(() => {
      if (this.element.currentTime >= targetSec - 0.005) {
        this.element.pause();
        this.stopAt = null;
        this.stopTimer = null;
        return;
      }
      // Timer callbacks can fire slightly early; keep watching until the target.
      this.scheduleStop(targetSec);
    }, ms);
  }

  private cancelStop(): void {
    this.stopAt = null;
    if (this.stopTimer) {
      clearTimeout(this.stopTimer);
      this.stopTimer = null;
    }
  }
}
