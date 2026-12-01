import { Fragment, type ReactNode } from "react";

import { href } from "../lib/router";
import { type ThemeChoice, useTheme } from "../lib/theme";

export interface Crumb {
  label: string;
  to?: string;
}

const NEXT_THEME: Record<ThemeChoice, ThemeChoice> = { system: "dark", dark: "light", light: "system" };
const THEME_LABEL: Record<ThemeChoice, string> = { system: "◐ Auto", dark: "● Dark", light: "○ Light" };

function BrandMark() {
  return (
    <svg className="brand-mark" viewBox="0 0 32 32" aria-hidden="true">
      <circle cx="16" cy="16" r="14" fill="var(--accent)" />
      <path d="M19 10l-7 6 7 6" stroke="#fff" strokeWidth="3" fill="none" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

export function Shell({ crumbs = [], children }: { crumbs?: Crumb[]; children: ReactNode }) {
  const [theme, setTheme] = useTheme();
  return (
    <div className="shell">
      <header className="topbar">
        <a className="brand" href={href()}>
          <BrandMark />
          REWIND
        </a>
        <nav className="crumbs" aria-label="Breadcrumb">
          {crumbs.map((c, i) => (
            <Fragment key={`${c.label}-${i}`}>
              <span aria-hidden="true">/</span>
              {c.to ? <a href={c.to}>{c.label}</a> : <span aria-current="page">{c.label}</span>}
            </Fragment>
          ))}
        </nav>
        <span className="topbar-spacer" />
        <a className="btn btn-ghost" href={href("onboard")} title="Bring your own multi-agent workflow (8-step gated flow)">
          + Your Agents
        </a>
        <a className="btn btn-ghost" href={href("guide")} title="Enterprise guide to topologies, routing, cost mix and governance">
          Guide
        </a>
        <a className="btn btn-ghost" href={href("insights")} title="History per team and topology, and the Advisor's picks">
          Insights
        </a>
        <a className="btn btn-ghost" href="/recorder" title="Benchmark analytics and span-level replay">
          Flight Recorder
        </a>
        <button
          type="button"
          className="btn btn-ghost"
          onClick={() => setTheme(NEXT_THEME[theme])}
          aria-label={`Theme: ${theme}. Switch to ${NEXT_THEME[theme]}`}
        >
          {THEME_LABEL[theme]}
        </button>
      </header>
      <main className="page">{children}</main>
    </div>
  );
}
