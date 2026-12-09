import { useRef, type ComponentProps, type RefObject } from "react";
import { MediaPlaybackControls, useMediaPreload } from "./MediaPlaybackControls";

export function AudioPlayer({
  ref,
  preload,
  label,
  ...props
}: Omit<ComponentProps<"audio">, "ref" | "controls"> & {
  ref?: RefObject<HTMLAudioElement | null>;
  label?: string;
}) {
  const wrapper = useRef<HTMLDivElement>(null);
  const localRef = useRef<HTMLAudioElement>(null);
  const audioRef = ref ?? localRef;
  const loading = useMediaPreload(wrapper, preload);

  return (
    <div className="media-audio-player" ref={wrapper}>
      <audio {...props} ref={audioRef} preload={loading} hidden />
      <MediaPlaybackControls mediaRef={audioRef} label={label ?? props["aria-label"] ?? "音频"} src={props.src} />
    </div>
  );
}
