"use client";

import { useEffect, useState } from "react";
import { getSetupSummary, type SetupSummary } from "@/lib/api";

/** §4.4: the five plain-language answers about a connection, from the
 *  live GET /integrations/{id}/setup-summary — account/workspace, what it
 *  can do, where the definitions came from and what was tested, who can
 *  use it, and what update/disconnect does. */
export default function ConnectionSummary({ mcpId }: { mcpId: string }) {
  const [summary, setSummary] = useState<SetupSummary | null>(null);
  const [error, setError] = useState("");
  const [open, setOpen] = useState(false);

  useEffect(() => {
    if (!open || summary || error) return;
    let alive = true;
    getSetupSummary(mcpId)
      .then((data) => { if (alive) setSummary(data); })
      .catch((err: unknown) => {
        if (alive) setError(err instanceof Error ? err.message : "Could not load the connection details.");
      });
    return () => { alive = false; };
  }, [open, mcpId, summary, error]);

  return (
    <details className="connection-summary" onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)}>
      <summary>Connection details — what this app can do, and what sharing or removing it means</summary>
      {error && <p className="connection-summary-error">{error}</p>}
      {!error && !summary && <p className="connection-summary-loading">Loading the connection details…</p>}
      {summary && (
        <div className="connection-summary-grid">
          <section>
            <h4>Account &amp; workspace</h4>
            <ul>
              <li>Connector owner: <code>{summary.q1_account_and_workspace.connector_owner}</code></li>
              <li>Scope: {summary.q1_account_and_workspace.workspace_scope}</li>
              <li>Credentials: {summary.q1_account_and_workspace.credentials_account}</li>
            </ul>
          </section>
          <section>
            <h4>What it can do</h4>
            <ul>
              {(summary.q2_operations_and_permissions.operations || []).map((op) => (
                <li key={op.name}>
                  <code>{op.name}</code> — {op.description || op.kind}
                  {op.tested
                    ? <span className="connection-tested"> · tested{op.tested_scope ? `: ${op.tested_scope}` : ""}</span>
                    : <span className="connection-untested"> · not tested yet (blocked until Run Test passes)</span>}
                </li>
              ))}
            </ul>
            <p>Permissions: {Array.isArray(summary.q2_operations_and_permissions.permissions_needed)
              ? summary.q2_operations_and_permissions.permissions_needed.join(", ") || "none declared"
              : summary.q2_operations_and_permissions.permissions_needed}</p>
          </section>
          <section>
            <h4>Where the definitions came from</h4>
            <p>{summary.q3_definitions_and_testing.source}</p>
            <p>{summary.q3_definitions_and_testing.operations_tested} of {summary.q3_definitions_and_testing.operations_total} operations tested. {summary.q3_definitions_and_testing.note}</p>
          </section>
          <section>
            <h4>Who can use it</h4>
            <p>Discover: {summary.q4_discovery_and_invocation.can_discover.join("; ")}</p>
            <p>{summary.q4_discovery_and_invocation.can_invoke}</p>
          </section>
          <section>
            <h4>If you update, disconnect, or revoke it</h4>
            <ul>
              <li>Update: {summary.q5_update_disconnect_revoke.update}</li>
              <li>Disconnect or revoke: {summary.q5_update_disconnect_revoke.disconnect_or_revoke}</li>
              <li>Existing workflows: {summary.q5_update_disconnect_revoke.existing_workflows}</li>
            </ul>
          </section>
        </div>
      )}
    </details>
  );
}
