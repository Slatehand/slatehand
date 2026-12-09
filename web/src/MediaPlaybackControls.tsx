import { useEffect, useId, useRef, useState, type RefObject } from "react";
import "./media_playback.css";

const TENTHS_PER_SECOND = 10;
const SEEK_DIRECTION: Readonly<Record<string, number | undefined>> = {
  ArrowLeft: -1,
  ArrowDown: -1,
  ArrowRight: 1,
  ArrowUp: 1,
};

function toTenths(seconds: number) {
  return Number.isFinite(seconds) ? Math.round(Math.max(0, seconds) * TENTHS_PER_SECOND) : 0;
}

function formatClock(tenths: number) {
  const minutes = Math.floor(tenths / 600);
  const seconds = Math.floor(tenths / 10) % 60;
  return `${minutes}:${String(seconds).padStart(2, "0")}.${tenths % 10}`;
}

export function useMediaPreload(ref: RefObject<Element | null>, preload?: string) {
  const [nearViewport, setNearViewport] = useState(() => typeof IntersectionObserver === "undefined");

  useEffect(() => {
    if (preload !== undefined || nearViewport || ref.current === null) return;
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) setNearViewport(true);
    }, {rootMargin: "200px 0px"});
    observer.observe(ref.current);
    return () => observer.disconnect();
  }, [ref, preload, nearViewport]);

  return preload ?? (nearViewport ? "metadata" : "none");
}

export function MediaPlaybackControls({
  mediaRef,
  fullscreenRef,
  label,
  src,
}: {
  mediaRef: RefObject<HTMLMediaElement | null>;
  fullscreenRef?: RefObject<HTMLDivElement | null>;
  label: string;
  src?: string;
}) {
  const [current, setCurrent] = useState(0);
  const [duration, setDuration] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [muted, setMuted] = useState(false);
  const [volume, setVolume] = useState(1);
  const [rate, setRate] = useState(1);
  const [failed, setFailed] = useState(false);
  const [fullscreen, setFullscreen] = useState(false);
  const optionsId = useId();
  const optionsRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const media = mediaRef.current;
    if (!media) return;
    let frame = 0;
    let displayedTime = -1;

    const updateClock = () => {
      const time = media.currentTime;
      const nextTime = time >= media.duration ? time : toTenths(time) / TENTHS_PER_SECOND;
      if (nextTime === displayedTime) return;
      displayedTime = nextTime;
      setCurrent(nextTime);
    };

    function tick() {
      updateClock();
      frame = requestAnimationFrame(tick);
    }

    const updatePlayback = () => {
      const active = !media.paused && !media.ended;
      setPlaying(active);
      cancelAnimationFrame(frame);
      updateClock();
      if (active) frame = requestAnimationFrame(tick);
    };

    const updateMetadata = () => {
      const length = media.duration;
      setDuration(Number.isFinite(length) && length > 0 ? length : 0);
      setFailed(Boolean(media.error));
      updatePlayback();
    };

    const updateVolume = () => {
      setMuted(media.muted);
      setVolume(media.volume);
    };

    const updateRate = () => setRate(media.playbackRate);

    const listeners = {
      loadedmetadata: updateMetadata,
      durationchange: updateMetadata,
      emptied: updateMetadata,
      error: updateMetadata,
      play: updatePlayback,
      pause: updatePlayback,
      ended: updatePlayback,
      timeupdate: updateClock,
      seeking: updateClock,
      seeked: updateClock,
      volumechange: updateVolume,
      ratechange: updateRate,
    };
    for (const [event, listener] of Object.entries(listeners)) media.addEventListener(event, listener);
    updateMetadata();
    updateVolume();
    updateRate();
    return () => {
      for (const [event, listener] of Object.entries(listeners)) media.removeEventListener(event, listener);
      cancelAnimationFrame(frame);
    };
  }, [mediaRef, src]);

  useEffect(() => {
    if (!fullscreenRef) return;
    const updateFullscreen = () => setFullscreen(document.fullscreenElement === fullscreenRef.current);
    document.addEventListener("fullscreenchange", updateFullscreen);
    return () => document.removeEventListener("fullscreenchange", updateFullscreen);
  }, [fullscreenRef]);

  function togglePlayback() {
    const media = mediaRef.current;
    if (!media) return;
    if (media.paused || media.ended) {
      setFailed(false);
      void media.play()?.catch((error: DOMException) => {
        if (error.name !== "AbortError") setFailed(true);
      });
    } else {
      media.pause();
    }
  }

  function seek(seconds: number) {
    const media = mediaRef.current;
    if (!media || duration <= 0) return;
    const time = Math.min(duration, Math.max(0, seconds));
    media.currentTime = time;
    setCurrent(time);
  }

  function toggleFullscreen() {
    const player = fullscreenRef?.current;
    if (!player) return;
    if (document.fullscreenElement === player) {
      void document.exitFullscreen().catch(() => undefined);
    } else {
      void player.requestFullscreen().catch(() => undefined);
    }
  }

  const video = fullscreenRef !== undefined;
  const currentTime = formatClock(toTenths(current));
  const durationTime = duration > 0 ? formatClock(toTenths(duration)) : "–:––.–";
  const canUsePictureInPicture = video && document.pictureInPictureEnabled;

  return (
    <div className="media-playback-controls">
      <button type="button" aria-label={`${playing ? "暂停" : "播放"} ${label}`} onClick={togglePlayback}>
        <span aria-hidden="true">{playing ? "❚❚" : "▶"}</span>
      </button>
      <span className="media-playback-clock">{currentTime} / {durationTime}</span>
      <input
        type="range"
        className="media-playback-seek"
        aria-label={`${label} 播放进度`}
        aria-valuetext={`${currentTime} / ${durationTime}`}
        min={0}
        max={duration || 1}
        step="any"
        value={Math.min(current, duration)}
        disabled={duration <= 0}
        onChange={(event) => {
          const seconds = event.currentTarget.valueAsNumber;
          seek(seconds === duration ? duration : toTenths(seconds) / TENTHS_PER_SECOND);
        }}
        onKeyDown={(event) => {
          const direction = SEEK_DIRECTION[event.key];
          if (direction === undefined) return;
          event.preventDefault();
          const time = mediaRef.current?.currentTime ?? 0;
          seek(time + direction / TENTHS_PER_SECOND);
        }}
      />
      <div className="media-playback-actions">
        <button type="button" aria-label={`${muted ? "取消静音" : "静音"} ${label}`} onClick={() => {
          if (mediaRef.current) mediaRef.current.muted = !mediaRef.current.muted;
        }}>
          {muted ? "开声" : "静音"}
        </button>
        {video && document.fullscreenEnabled ? (
          <button type="button" aria-label={fullscreen ? "退出全屏" : "全屏"} title={fullscreen ? "退出全屏" : "全屏"} onClick={toggleFullscreen}>
            <span aria-hidden="true">{fullscreen ? "⊡" : "⛶"}</span>
          </button>
        ) : null}
        <button type="button" aria-label={`${label} 播放选项`} popoverTarget={optionsId} onClick={(event) => {
          const panel = optionsRef.current;
          if (!panel) return;
          const anchor = event.currentTarget.getBoundingClientRect();
          panel.style.left = `${Math.max(8, anchor.right - 176)}px`;
          panel.style.top = anchor.top < 190 ? `${anchor.bottom + 6}px` : "";
          panel.style.bottom = anchor.top < 190 ? "" : `${window.innerHeight - anchor.top + 6}px`;
        }}>
          <span aria-hidden="true">⋯</span>
        </button>
      </div>
      <div id={optionsId} ref={optionsRef} popover="auto" className="media-playback-options">
        <label>
          音量
          <input type="range" min={0} max={1} step={0.01} value={muted ? 0 : volume} onChange={(event) => {
            const media = mediaRef.current;
            if (!media) return;
            media.volume = event.currentTarget.valueAsNumber;
            media.muted = false;
          }} />
        </label>
        <label>
          播放速度
          <select value={rate} onChange={(event) => {
            if (mediaRef.current) mediaRef.current.playbackRate = Number(event.currentTarget.value);
          }}>
            {[0.25, 0.5, 0.75, 1, 1.25, 1.5, 1.75, 2].map((speed) => (
              <option key={speed} value={speed}>{speed}×</option>
            ))}
          </select>
        </label>
        {src ? <a href={src} download>下载</a> : null}
        {canUsePictureInPicture ? (
          <button type="button" disabled={duration <= 0} onClick={() => {
            const element = mediaRef.current as HTMLVideoElement;
            const change = document.pictureInPictureElement === element
              ? document.exitPictureInPicture()
              : element.requestPictureInPicture();
            void change.catch(() => undefined);
            optionsRef.current?.hidePopover();
          }}>画中画</button>
        ) : null}
      </div>
      {failed ? <small className="media-playback-error" role="status">无法播放此媒体</small> : null}
    </div>
  );
}
