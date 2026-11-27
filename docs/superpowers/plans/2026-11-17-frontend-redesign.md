# Frontend Redesign Implementation Plan

**Goal:** Unify the industrial manual workbench across chat, graph and administration while preserving current behavior.

**Architecture:** Update shared tokens and workspace shell, then refine task-specific views and shared controls. Keep existing Vue components, API and state ownership; do not replace the native graph iframe.

**Tech Stack:** Vue 3, TypeScript, CSS, Vitest, Vite.

**Spec:** `docs/superpowers/specs/2026-11-16-frontend-redesign-design.md`

## Global Constraints

- Preserve existing uncommitted voice fixes, routes, permissions, state and backend contracts; do not add dependencies or invent runtime data.
- Use semantic controls, visible focus, responsive layouts and reduced motion; verify browser rendering and disclose unavailable states.

## Review Focus

- Narrow viewport: navigation, controls and tables must not cause page-level clipping.
- Long names and identifiers: allow wrapping or local scrolling rather than hiding data.
- Loading, error and empty states: preserve their existing meaning and actionability.
- Keyboard navigation: the mobile menu and focus indicators must remain usable.
- Voice and evidence: preserve current interactions and regression coverage.

### Task 1: Shared shell and visual system

**Files:** `frontend/src/styles/tokens.css`, `frontend/src/layouts/WorkspaceLayout.vue`.

- [ ] Establish role-based colors, typography, spacing and responsive navigation; keep session and permission behavior.
- [ ] Verify existing frontend tests and desktop/narrow shell in browser.

### Task 2: Chat and graph

**Files:** `frontend/src/views/ChatView.vue`, `frontend/src/views/GraphView.vue`, `frontend/src/components/chat/*.vue`, `frontend/src/components/graph/*.vue`.

- [ ] Refine hierarchy, evidence, composer, prompt lists and graph controls with shared styles; preserve voice and graph behavior.
- [ ] Run component tests and inspect empty, populated and narrow layouts with controlled data where needed.

### Task 3: Admin pages and verification

**Files:** `frontend/src/views/admin/*.vue`, `frontend/src/components/admin/*.vue`, shared styles.

- [ ] Harmonize headings, forms, tables, status and actions across all admin pages without changing authorization.
- [ ] Run complete frontend tests and build; inspect representative admin states, review all modified files and report remaining gaps.
