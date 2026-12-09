import { useRef, type ComponentProps } from "react";
import { MediaPlaybackControls, useMediaPreload } from "./MediaPlaybackControls";

export function VideoPreview({
  controls,
  preload,
  ...props
}: Omit<ComponentProps<"video">, "ref">) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const wrapper = useRef<HTMLDivElement>(null);
  const loading = useMediaPreload(videoRef, preload);
  const video = <video playsInline {...props} ref={videoRef} preload={loading} />;

  return controls ? (
    <div className="media-video-player" ref={wrapper}>
      {video}
      <MediaPlaybackControls
        mediaRef={videoRef}
        fullscreenRef={wrapper}
        label={props["aria-label"] ?? "视频"}
        src={props.src}
      />
    </div>
  ) : video;
}
