interface Props {
  position: number;
  total: number;
  following: boolean;
  playing: boolean;
  onSeek: (position: number) => void;
  onPlay: () => void;
  onPause: () => void;
  onLive: () => void;
}

/** The REWIND scrubber: pause, step and drag through the event stream; jump back to live. */
export function Scrubber({ position, total, following, playing, onSeek, onPlay, onPause, onLive }: Props) {
  const atEnd = position >= total;
  return (
    <div className="scrubber" role="group" aria-label="Replay controls">
      <button type="button" className="btn btn-icon btn-ghost" onClick={() => onSeek(0)} aria-label="Rewind to start" disabled={position === 0}>
        ⏮
      </button>
      <button type="button" className="btn btn-icon btn-ghost" onClick={() => onSeek(Math.max(0, position - 1))} aria-label="Step back" disabled={position === 0}>
        ◀
      </button>
      {playing ? (
        <button type="button" className="btn btn-icon" onClick={onPause} aria-label="Pause replay">
          ⏸
        </button>
      ) : (
        <button type="button" className="btn btn-icon" onClick={onPlay} aria-label="Play replay" disabled={atEnd && following}>
          ▶
        </button>
      )}
      <button type="button" className="btn btn-icon btn-ghost" onClick={() => onSeek(Math.min(total, position + 1))} aria-label="Step forward" disabled={atEnd}>
        ▶︎|
      </button>
      <input
        type="range"
        min={0}
        max={Math.max(total, 1)}
        value={position}
        onChange={(e) => onSeek(Number(e.target.value))}
        aria-label="Event position"
        aria-valuetext={`event ${position} of ${total}`}
      />
      <span className="pos num">
        {position} / {total}
      </span>
      <button type="button" className={`btn${following ? " btn-primary" : ""}`} onClick={onLive} aria-pressed={following}>
        {following ? "● Live" : "Go live"}
      </button>
    </div>
  );
}
