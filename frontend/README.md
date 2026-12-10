# PaperPilot frontend

Stage 07 defaults browser API calls to same-origin `/api/v1/*` and uses standalone production output with two build workers. Native split-port development must explicitly set `NEXT_PUBLIC_API_BASE_URL` or use a same-origin proxy. Public variables are fixed during build; never use them for secrets. See [container setup](../docs/deployment-zh.md).

Stage 06 extends the existing Next.js 16.4.6 / React 19.3.0 application. No new dependency.

Read [the complete frontend runbook](../docs/frontend-research-workbench.md) for API contracts, safe environment,
auth/workspace lifetime, document processing, Search/QA, citations/PDF and isolated Mock preview commands.
The legacy library and regressions are retained at /legacy-library.

From this directory: npm.cmd ci, npm.cmd run dev (port3000 by default), npm.cmd run typecheck,
npm.cmd run lint, npm.cmd run build. For the test preview, use port3100 and loopback Mock API8766;
see runbook. npm.cmd run test:e2e uses installed Edge and desktop/mobile emulation.

Never put supplier API keys, database credentials or JWT signing keys in frontend environment or bundles.
NEXT_PUBLIC_API_BASE_URL defaults to http://localhost:8000. NEXT_PUBLIC_TEST_MODE=mock is only for isolated
synthetic preview/testing; unset it for formal builds. No production model call is needed to build the UI.
