# PCB manufacturing profiles

These commands support rigid, two-, four- and six-layer projects saved by
KiCad 10 (PCB format `20260206`). Passing DRC alone does not establish
supplier compatibility. The bundled example uses invented values for testing.

## Designer workflow

1. Select the layer count in KiCad, save and close the editor. Run
   `hw profile init --dry-run`, then `hw profile init`. Edit the resulting
   `manufacturing/board.json` to reflect the design. To supply partial values
   during initialization, use `hw profile init --from overrides.json`, e.g.
   `{"required":{"min_clearance_mm":0.25},"recommended":{"via_drill_mm":0.35}}`.
   Initialization only creates this file; it leaves the KiCad project alone.
    For an existing project, `hw profile adopt --dry-run` previews supported
    global rules and Default net-class values copied into `board.json`.
    Review unmapped settings and then run `hw profile adopt`. If a board input
    already exists and would change, adoption requires `--replace-settings`;
    it never edits KiCad files.
2. `hw profile list` lists bundled manufacturer IDs. It is empty until
   reviewed profiles are added. Use an ID or a path ending in `.json`
   for each candidate. Paths are relative to the working directory or `-C`.
3. `hw profile compare a.json b.json` reports inputs, proposed changes,
   incompatibilities, missing evidence and review items. Add `--drc` to
   check the proposed geometry constraints for each compatible option in
   a temporary copy. Reports include up to five findings with coordinates.
   This checks all current geometry, including pre-existing errors.
4. `hw profile apply a.json --dry-run` includes the DRC preview. Inspect
   the changes, then run `hw profile apply a.json`. It updates the selected
   snapshot, board application record and affected native files. Review
   `git status` and `git diff`, including the two new files when first added.
   Stage and commit them together. The command leaves the Git index alone.
   A partial profile can be applied for design-time constraints, but its
   unknown applicable fields remain visible and it cannot qualify the board
   for fabrication.
5. `hw profile check` verifies the two saved inputs and native settings
   offline. `hw check` also runs ERC, DRC with zone refill and schematic
   parity on the actual project. Before selection, ordinary checks remain
   available. A weaker required rule, construction mismatch or conflict
   fails both checks. Stronger native settings are retained. The optional
   `applied` digests flag changes for review. Native manual configuration
   is valid without them. Unknown applicable supplier limits fail `profile
   check` and block staging while leaving ordinary design checks usable.
   To reapply the saved supplier after editing board requirements, omit the
   candidate: `hw profile apply --dry-run`, then `hw profile apply`.
   `hw profile deselect` removes the selected supplier snapshot and clears
   profile ownership while preserving native KiCad settings. Reconcile those
   settings manually or adopt them into board inputs before selecting another
   supplier.

If applying would replace an existing physical stackup on first adoption
or after a manual edit, review the differences. Move intended
limits into the board input. Explicitly pass `--replace-settings` to accept
the replacement. The command checks for KiCad locks and concurrent file
edits and rolls back earlier writes on a save failure.

DRC errors block adoption by default. For unfinished layouts (including
the blank template's missing outline), `--allow-drc-errors` permits adoption
while retaining the findings. It cannot bypass conflicts or missing evidence.
Fix errors and inspect warnings before release. The preview uses the
project's DRC severities and exclusions and does not check schematic parity.
Check custom rule syntax in KiCad: the CLI can omit a malformed custom
rule without reporting a syntax error.

## Two inputs per comparison

| Input | Contents | Where it lives |
|---|---|---|
| `manufacturing/board.json` | Required limits, layer count, optional thickness and copper constraints, and routing preferences | The board repository, initialized from [one template](../src/hlupv_hardware/profiles/defaults.json). |
| `manufacturing/manufacturer.json` | Capabilities of one service and construction, physical stackup, source evidence and sponsorship instructions | The board repository retains a complete snapshot of the selected profile. |

Use the same workflow for all boards. Start with **one set of board defaults**.
When creating the board, fill only unspecified settings from the template.
Keep the resulting values, including adopted defaults, in the board input.
An explicit board choice replaces its corresponding default. A missing
supplier capability stays unknown. Never fill it from a board default.
Manufacturer fields are `known` when a sourced numeric limit is present,
`unknown` when the service has not established it, or `not_applicable` only
when the documented process genuinely does not use that feature. Unknown
applicable limits and unavailable physical stackup are surfaced by compare
and prevent fabrication qualification; `not_applicable` is not a substitute
for missing evidence.

The schema 3 `qualification` field is `synthetic` for fixtures, `pending`
while gathering evidence and `qualified` after independent engineering
review of a specific process. Only the last is eligible for staging.
Record hole/via process exceptions as e.g.
`"not_applicable": {"min_via_diameter_mm": "Single-sided routing, no vias"}`.
The corresponding supplier and board minimum must both be null or absent,
and native features must agree. Board minima remain binding even where
supplier information is unknown. A complete physical stackup is required
for fabrication under the current rigid 2/4/6-layer model. Native previews
use the KiCad layer table alone and support even counts through 32.

Template updates require explicit adoption. More templates can be added later
if repeated design needs justify them. Board categories do not select
different review procedures.

## Combine the inputs

Compare values only when their scope, units and measurement definitions agree.
Schema version 3 supports eight global minima for conventional through-hole
designs and records the selected supplier configuration separately from
capability limits.
Use the strictest applicable value across layers for each global rule.

1. Take the larger minimum for each rule. Require matching copper layer counts.
   If specified, `min_thickness_mm` and `max_thickness_mm` must accommodate
   the entire supplier tolerance range. Compare `min_outer_copper_mm` and
   `min_inner_copper_mm` with the thinnest corresponding stackup layers.
2. Select routing defaults within the allowed range. Prefer the board's
   recommendation where feasible. Show any adjustment and its reason.
   A recommendation alone must never create a DRC failure.
3. Derive a minimum via diameter of at least the minimum drill plus twice
   the minimum annular ring. Repeat with the preferred drill for routing.
   Recommended clearance is advisory because KiCad enforces net-class clearance.
4. Keep net-, layer- and area-specific requirements in KiCad. Review the
   precedence and scope of custom rules manually.

Example in mm, for one layer and process:

| Board minimum | Preferred width | Supplier minimum | Enforced minimum | Routing default |
|---:|---:|---:|---:|---:|
| 0.12 | 0.20 | 0.15 | 0.15 | 0.20 |
| 0.12 | 0.20 | 0.25 | 0.25 | 0.25 |

A power net requiring 0.80 mm still needs that minimum in both cases.
KiCad's [global minimum constraints](https://docs.kicad.org/10.0/en/pcbnew/pcbnew.html)
apply everywhere. Use scoped rules for stricter local limits. A net class's
preferred track width only guides routing.

Hardware Tools manages the eight project minima, `Default` net-class
track width, clearance, via diameter and drill, and the physical thickness,
copper, dielectrics and mask thickness in the PCB. The board thickness is
the stackup sum including both masks. It preserves artwork, colors, finish,
net assignments, other net classes, differential-pair dimensions, routing
presets, custom `.kicad_dru` rules and layer count. Check these independently.
Locked or unsupported stackup structures require manual review in KiCad.

Keep the native KiCad project and PCB
under version control, alongside the inputs. Never infer the board's
original requirements from these combined settings: a limit imposed by a
previous manufacturer could otherwise persist after a switch.

## Layer functions and physical construction

Suggested starting arrangements, top to bottom:

| Copper layers | Layer functions |
|---|---|
| 2 | Signals and power / predominantly ground |
| 4 | Signals / ground / power or reference / signals |
| 6 | Signals / ground / signals / power / ground / signals |

Review the return path for each critical signal. The same layer functions
can be implemented with different dielectric and copper thicknesses.
Ordinary layout can begin with board defaults. Select a documented physical
construction before routing features that depend on it, including controlled
impedance. Check copper, plating, isolation and thermal assumptions wherever
they affect the design. Confirm an actual service before fabrication release.

## Obtain a manufacturer profile once

Follow the [authoring guide](../src/hlupv_hardware/profiles/manufacturers/AUTHORING.md)
and [JSON Schema](../src/hlupv_hardware/profiles/schema.json). A maintainer
can ask an AI assistant to draft a profile from official sources. The CLI
validates inputs locally; a reviewer checks the values against those sources.
Supplier-specific downloaders can be added if updates become frequent.

Examples of source material, checked 2026-12-20:

- [Eurocircuits configurator exports](https://www.eurocircuits.com/altium-designer-templates-with-eurocircuits-design-rules/)
  include `.RUL` and `.stackupx` files generated for a basket configuration.
  Verify the mapping with a sample export before relying on an importer.
  Its [classification rules](https://www.eurocircuits.com/pcb-classification-drill-class/)
  measure annular rings from the production tool. The [drilling guide](https://www.eurocircuits.com/technical-guidelines/pcb-design-guidelines/drilled-holes/)
  distinguishes that diameter from the finished hole. Preserve this distinction
  when deriving equivalent KiCad checks.
- [JLCPCB stackups](https://jlcpcb.com/impedance) expose named constructions
  and dimensions in HTML. Match the selected construction and copper options
  to the [service capabilities](https://jlcpcb.com/capabilities/pcb-capabilities).
  A layer count and nominal board thickness alone cannot identify a stackup.

Keep the previous reviewed profile until a replacement has been checked.

## Compare, switch and reproduce

Compare the same board against each candidate independently, without editing
the project. Show geometry conflicts, unknowns, stackup differences, required
electrical review and sponsorship instructions for each option. Initially,
use a free-text sponsorship field on the selected manufacturer profile, e.g.
“Place the supplied Eurocircuits logo on the silkscreen” when the agreement
requires it. Review these obligations manually, including changes when
switching sponsors.

On explicit adoption, commit the selected profile snapshot, board input and
corresponding KiCad settings together. Preserve the previous state in Git.
Recompute from the board input and the new profile. Leave copper, vias,
placement and artwork untouched. Review affected features, make necessary
layout changes in KiCad, rerun DRC and resolve outstanding checks before
release. Automatic geometry changes and sponsorship checks are deferred.

A historical checkout provides the exact inputs and applied settings
without downloading profiles or consulting current defaults. The `applied`
section of the board input records the tool version and SHA-256 digests of
the inputs and managed settings. These detect changes; they do not prove
approval. Inspection never rewrites the board. The two files cover only
manufacturing. General board metadata, engineering calculations and broader
requirements management remain separate.
