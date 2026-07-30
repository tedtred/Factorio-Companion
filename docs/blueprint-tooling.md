# Blueprint Tooling Decision

## Goal

Use mature blueprint ideas to shorten development without giving an external
library authority over live gameplay. The companion needs reusable geometry,
fast spatial validation, blueprint import/export, and mod-aware diagnostics.
Factorio must still decide whether an entity can be placed, and approval must
still bind the exact executable revision.

## Projects Reviewed

- [Buildasaurus/Factorio-Blueprint-Generator](https://github.com/Buildasaurus/Factorio-Blueprint-Generator)
  has a useful separation between production solving and geometric layout. Its
  current implementation is an experimental server with a hard-coded circuit
  example, randomized/spring placement, a sparse grid, and A* routing. We reuse
  the separation and bounded-search ideas, not its service stack or randomized
  layout.
- [orborde/Factorio-Blueprint-Generator](https://github.com/orborde/Factorio-Blueprint-Generator)
  is a close fork of the same implementation. It does not justify a second
  dependency or adapter.
- [factorio-draftsman](https://github.com/redruin1/factorio-draftsman) is the
  mature option for blueprint strings, validation, spatial queries, and
  mod-aware prototype data. Its richer dependency and data-loading stack is
  useful for tooling, but unnecessary for the runtime-critical path.

All three projects use permissive MIT licensing. No source code or bundled
prototype data has been copied into Factorio Companion.

## Adopted Design

`BlueprintIR` is the stable internal boundary:

```text
typed AI topology
    -> deterministic capability compiler
    -> BlueprintIR
    -> native structural validation
    -> optional Draftsman diagnostics/export
    -> live Factorio validate_plan
    -> preview, approval, execution
```

The IR includes stable entity IDs, names, positions, directions, recipes,
properties, collision boxes, tiles, wires, and typed ports. `SparseSpatialIndex`
supports bounded overlap queries. `BlueprintTemplate` provides deterministic
rotation and translation. `DeterministicTemplateCache` binds artifacts to the
template version, capability fingerprint, world profile, and compiler inputs.

`PlanBlueprintCompiler` converts immutable plan actions to IR using dimensions
and recipe availability from the live prototype catalog. Its fingerprint is
included in the deterministic mission quote. A structural failure is returned
to the topology repair loop before any proposal is staged.

The shared foreman registry exposes `inspect_plan_blueprint` for bounded
geometry diagnostics and `inspect_world_state` for the authoritative profile,
survey sectors, resource patches, and bootstrap checkpoint. These are
inspection tools only.

`NativeBlueprintCodec` handles Factorio blueprint strings without a mandatory
third-party dependency. It is intentionally limited to lossless fields the
companion owns. Factorio remains the final placement and recipe authority.

## Optional Draftsman Adapter

Install the pinned optional backend with:

```powershell
python -m pip install -e ".[blueprint]"
```

The adapter imports Draftsman lazily. A normal server, offline fallback, and all
core tests work without it. When available, bounded foreman inspection reports
the backend and can use it for additional diagnostics or interchange. A
Draftsman result cannot create actions, change coordinates, grant approval, or
override a Factorio validation failure.

## Deliberate Exclusions

- No random or force-directed layout in executable planning.
- No external web service for blueprint generation.
- No vendored prototype database that can drift from the running save.
- No dense grid proportional to world size.
- No model-authored coordinates or raw blueprint strings.
- No library result treated as proof that Factorio can place an entity.

This keeps the useful acceleration points small: templates, transforms, spatial
queries, serialization, and diagnostics. Recipe math, technology legality,
geometry, mission limits, execution, and verification stay deterministic and
testable inside the companion.
