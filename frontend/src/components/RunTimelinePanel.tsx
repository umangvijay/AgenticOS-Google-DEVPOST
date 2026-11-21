"use client";

import { useEffect, useState } from "react";
import { getRunTimeline, type RunTimeline } from "@/lib/api";

/** §4.6/§3.6: the readable action timeline for one run — what happened,
 *  where the output is, what the run needs from the user. Fetched from
 *  GET /workflows/{run_id}/timeline; entries carry their event ids so a
 *  reconnect can never duplicate them. */
export default function RunTimelinePanel({ runId }: { runId: string }) {
  const [timeline, setTimeline] = useState<RunTimeline | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!runId) return;
    let alive = true;
    // Reset asynchronously (post-render) — a synchronous setState inside the
    // effect would cascade renders (react-hooks/set-state-in-effect).
    const reset = Promise.resolve().then(() => {
      if (alive) { setTimeline(null); setError(""); }
    });
    getRunTimeline(runId)
      .then((data) => { if (alive) setTimeline(data); })
      .catch((err: unknown) => {
        if (alive) setError(err instanceof Error ? err.message : "Could not load the timeline.");
      });
    return () => { alive = false; void reset; };
  }, [runId]);

  if (!runId) return null;
  return (
    <section className="run-timeline-panel" aria-label="Run timeline">
      <h3>Run summary</h3>
      {error && <p className="execution-step-error">{error}</p>}
      {timeline && (
        <>
          <p className="run-timeline-state">State: <strong>{timeline.state}</strong></p>
          {timeline.needs_from_you && (
            <ul className="run-timeline-needs">
              {timeline.needs_from_you.map((n) => (
                <li key={n.task_id}>Needs from you — step <code>{n.task_id}</code>: {n.action}</li>
              ))}
            </ul>
          )}
          {timeline.outputs.length > 0 && (
            <div className="run-timeline-outputs">
              <h4>Outputs</h4>
              <ul>
                {timeline.outputs.map((o, i) => (
                  <li key={i}>{Object.entries(o).map(([k, v]) => (
                    <span key={k}>{k}: {k.endsWith("url") || k.endsWith("_id") ? <code>{v}</code> : v}{" "}</span>
                  ))}</li>
                ))}
              </ul>
            </div>
          )}
          <details className="run-timeline-entries">
            <summary>{timeline.entries.length} timeline {timeline.entries.length === 1 ? "entry" : "entries"}</summary>
            <ol>
              {timeline.entries.map((e, i) => (
                <li key={e.event_id || `${e.at}-${i}`}>
                  {e.at && <time dateTime={e.at}>{new Date(e.at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</time>}
                  {" "}{e.what}{e.task_id ? ` · ${e.task_id}` : ""}
                  {e.state ? ` · ${e.state}` : ""}
                  {e.message ? <span className="run-timeline-message"> — {e.message}</span> : null}
                </li>
              ))}
            </ol>
          </details>
        </>
      )}
      {!timeline && !error && <p className="execution-empty">Timeline loads when the run is known.</p>}
    </section>
  );
}
