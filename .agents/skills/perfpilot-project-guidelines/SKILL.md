---
name: perfpilot-project-guidelines
description: Keep PerfPilot's codebase coherent when scaffolding the project, adding a feature or module, moving files, introducing dependencies, or changing architectural boundaries. Use for structural decisions; ordinary focused edits should follow the existing local pattern without invoking this skill.
---

# PerfPilot Project Guidelines

Keep the repository easy to navigate and change under hackathon time pressure without creating throwaway architecture.

## Before changing structure

- Read the root `AGENTS.md`, project manifests, and the nearest relevant files.
- Prefer an established repository convention over this initial guidance once real patterns exist.
- Identify the user-visible outcome and the command or observation that will prove it works.
- Do not reorganize unrelated code as part of a feature or bug fix.

## Structural decisions

- Group substantial product code by feature or domain when that keeps related UI, state, services, and tests together.
- Keep application entry points, shared infrastructure, and genuinely reusable primitives separate from feature code.
- Create a shared abstraction only after at least two concrete callers need the same behavior, or when a boundary is required for security or testability.
- Keep tests close to the behavior they cover unless the chosen framework requires a dedicated test tree.
- Centralize environment parsing and configuration. Never scatter raw environment-variable reads throughout product code.
- Keep secrets and generated output out of version control. Provide an example environment file when setup requires variables.
- Keep UI, business logic, and external-service access separable. UI code should not directly own persistence or third-party API details when a small service boundary is sufficient.
- Avoid adding a dependency when the platform or an existing package already solves the problem clearly.

## Adding a feature

1. Place the feature beside related behavior; do not create a new top-level directory for a single small file.
2. Give the module a narrow public surface and keep implementation details local.
3. Add validation at trust boundaries such as forms, API inputs, stored data, and external responses.
4. Cover the risky or branching behavior with focused tests using the project's existing test style.
5. Update setup or architecture documentation only when the change alters how contributors run or understand the project.

## Verification and handoff

- Run the narrowest relevant test first, then the existing lint, type-check, and build commands affected by the change.
- Do not invent verification commands; use scripts declared by the project once manifests exist.
- Report the outcome, important structural choice, verification performed, and any remaining limitation.
- Revisit and narrow this skill after the project stack and stable directory layout are established.
