# Author a manufacturer profile

Create one JSON file per service and physical construction. Start with
`hw profile template draft.json` and replace **every** synthetic field.
Use [the schema](../schema.json) and [the example](../example.json) for
structure. Never use example dimensions to fill gaps in supplier data.

## Instructions for maintainers and AI assistants

1. Identify the exact service, layer count, stackup code, material, copper
   weights, process options and applicable commercial agreement. Give each
   construction a stable lowercase ID. Use `notes` for conditions that a
   designer needs to confirm and `sponsorship` for applicable obligations.
2. Use official supplier specifications or an authorized configurator export.
   In `sources`, cite each group of values with a URL or document reference,
   section or table and an ISO retrieval date. Include `revision` and
   `sha256` when available. Exclude credentials and private order data.
3. Use millimetres and at most six decimal places. Use finished physical
   dimensions. Record any conversion from production tooling or nominal
   copper weight, with the supplier's basis. Never infer a finished drill
   or guaranteed copper thickness from a nominal value alone.
4. Use hard minima for the selected process. For global KiCad constraints,
   take the strictest applicable limit across the supported features and
   layers. Keep the original conditions in the source references or `notes`.
   Do not treat promotional limits, recommendations or special-order options
   as standard capabilities.
5. Specify `construction.thickness_mm` and absolute symmetric `tolerance_mm`
   on the same measurement basis as the finished construction. List copper
   thicknesses top to bottom. Give one `core` or `prepreg` dielectric per
   gap with its material, thickness, relative permittivity and loss tangent.
   `mask_mm` applies to each face. Check that copper, dielectrics and both
   masks sum to a value inside the quoted tolerance. Confirm electrical
   data at the relevant frequency.
6. Put explanatory unresolved issues in `unknowns`. For every supported
   `limits` key use a positive number only when the value is sourced,
   otherwise use `null`. Map a key in `not_applicable` to a nonempty
   explanation only when the service and board genuinely omit that feature;
   the corresponding limit must still be `null`. A missing applicable limit
   is unknown and blocks fabrication qualification. Set `stackup` to `null`
   if it cannot be established; that also blocks qualification. For
   unsupported features such as microvias, sequential lamination or
   asymmetric masks, obtain engineering review before extending the model.
   Record the selected physical `configuration` (material, finish, copper,
   mask, panelization, impedance options and other order-relevant settings)
   from the same service evidence. Do not put quantities or purchase-order
   information here.
7. Run `hw profile validate draft.json`. Check the reported gaps, then have
   another engineer compare the draft with the cited specifications and
   confirm sponsorship terms. Validation cannot verify source accuracy.
   Partial profiles can inform design-time constraints but never authorize
   fabrication while applicable supplier data is unknown.
   Keep fixtures `synthetic`. Set `qualification` to `pending` while
   collecting real data. Only mark an independently reviewed, complete
   service `qualified`. Staging checks the status and applicable evidence.
   Put the reviewed file here as `<id>.json` and submit it for review.
   The test suite checks every bundled file. The next installed version
   exposes it through `hw profile list`. Existing boards retain their copy.

## Rule definitions

| Key in `limits` | Minimum measured in the design |
|---|---|
| `min_track_width_mm` | Track width |
| `min_clearance_mm` | Copper clearance between different nets |
| `min_copper_edge_clearance_mm` | Copper to board edge |
| `min_hole_clearance_mm` | Copper to hole edge, where KiCad applies hole clearance |
| `min_hole_to_hole_mm` | Edge-to-edge gap between holes |
| `min_drill_mm` | Through-hole drill diameter in the KiCad design |
| `min_annular_ring_mm` | Radial annular width around the design hole |
| `min_via_diameter_mm` | Overall through-via pad diameter |

Review any process constraints outside this table separately, including
solder mask webs, slots, edge plating, impedance, isolation, plating
tolerances and assembly clearances. A profile is a set of supported
checks for a specified construction. Confirm the final order with the fab.
