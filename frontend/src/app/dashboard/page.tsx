"use client";

import ChatComposer from "@/components/ChatComposer";

export default function DashboardPage() {
  return (
    <div className="workspace-home animate-fade-in-up">
      <div className="workspace-hero">
        <h1 className="workspace-title">Where should we begin?</h1>
        <p className="workspace-sub">
          Ask a question, explore an idea, or get help with your work.
        </p>
      </div>

      <div className="workspace-composer-wrap">
        <ChatComposer />
      </div>

      <details className="mcp-howto">
        <summary>Connect apps and build tools</summary>
        <ol>
          <li>
            <strong>OpenAPI URL.</strong> Paste the spec: “Create MCP tools from https://…/openapi.json then list …”
          </li>
          <li>
            <strong>Any HTTP API (no OpenAPI).</strong> “Build MCP tools for [app] so I can [list / get / create …]”
          </li>
          <li>
            <strong>Website (no API).</strong> Vault → save a short name like <code>mysite-login</code> (username/email + password).
            Chat: “Create MCP tools for https://…”. Then: “Log in with vault credential mysite-login and open home / use runOnSite …”
          </li>
        </ol>
        <p>
          The factory can register HTTP tools from OpenAPI or a REST sketch; websites use origin-locked browser tools. CAPTCHA, OTP, and MFA pause for you — Sandtable does not bypass them.
        </p>
      </details>
    </div>
  );
}
