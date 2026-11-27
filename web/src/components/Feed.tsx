import { useEffect, useRef, useState } from "react";

import { withoutToolLines } from "../lib/format";
import type { FeedItem } from "../lib/missionState";
import { Dot } from "./ui";

interface Props {
  items: FeedItem[];
  names: Record<string, string>;
  colors: Record<string, string>;
  follow: boolean;
  currentSeq: number | null;
}

const PREVIEW_CHARS = 420;

function Content({ text: raw }: { text: string }) {
  const [open, setOpen] = useState(false);
  const clean = withoutToolLines(raw);
  const text = open ? raw : clean.text;
  if (!raw) return null;
  const long = text.length > PREVIEW_CHARS;
  const expandable = long || clean.hidden > 0;
  return (
    <>
      {text && <div className="content">{open || !long ? text : `${text.slice(0, PREVIEW_CHARS)}…`}</div>}
      {expandable && (
        <button type="button" className="link-btn" onClick={() => setOpen((v) => !v)}>
          {open ? "Show less" : clean.hidden ? "Show raw message with tool lines" : "Show full message"}
        </button>
      )}
    </>
  );
}

export function Feed({ items, names, colors, follow, currentSeq }: Props) {
  const listRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const list = listRef.current;
    if (!list) return;
    if (follow) {
      list.scrollTop = list.scrollHeight;
    } else if (currentSeq != null) {
      list.querySelector(`[data-seq="${currentSeq}"]`)?.scrollIntoView({ block: "nearest" });
    }
  }, [items.length, follow, currentSeq]);

  const name = (id: string) =>
    id
      .split(",")
      .map((part) => names[part] ?? (part === "*" ? "everyone" : part === "USER" ? "mission" : part))
      .join(", ");

  return (
    <div className="feed-list" ref={listRef} aria-live={follow ? "polite" : "off"} aria-relevant="additions">
      {items.length === 0 && <p className="muted" style={{ padding: 12 }}>Waiting for the first message…</p>}
      {items.map((item) => {
        const current = item.seq === currentSeq;
        if (item.kind === "step") {
          return (
            <article key={item.seq} data-seq={item.seq} className={`feed-item${current ? " current" : ""}`}>
              <div className="who">
                <Dot color={colors[item.agent] ?? "var(--text-muted)"} />
                {name(item.agent)} <span className="muted">→</span> {name(item.to)}
                <span className="meta num">
                  hop {item.hop} · {(item.promptTokens + item.completionTokens).toLocaleString()} tok
                </span>
              </div>
              {item.tools.length > 0 && (
                <div className="tool-list" aria-label="Tool calls">
                  {item.tools.map((t) => (
                    <span
                      key={t.seq}
                      className={`tool${t.blocked ? " blocked" : t.ok ? "" : " fail"}`}
                      title={`${t.args}\n→ ${t.output}`}
                    >
                      {t.blocked ? "✋ " : t.ok ? "" : "✗ "}
                      {t.tool}
                    </span>
                  ))}
                </div>
              )}
              <Content text={item.content} />
            </article>
          );
        }
        if (item.kind === "block") {
          return (
            <article key={item.seq} data-seq={item.seq} className={`feed-item block${current ? " current" : ""}`}>
              <div className="who">
                ✋ Blocked: {name(item.agent)} tried <code>{item.tool}</code>
              </div>
              <div className="content">
                {item.principle ? `Principle ${item.principle}` : `Rule ${item.rule}`}: {item.reason.replace(/^blocked by policy \([^)]*\):\s*/, "")}
              </div>
            </article>
          );
        }
        return (
          <article key={item.seq} data-seq={item.seq} className={`feed-item note ${item.tone}${current ? " current" : ""}`}>
            {item.agent ? `${name(item.agent)}: ` : ""}
            {item.text}
          </article>
        );
      })}
    </div>
  );
}
