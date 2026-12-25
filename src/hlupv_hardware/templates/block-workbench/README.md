# Design-block workbench

This is a disposable KiCad project for developing and testing shared design
blocks. The project-specific `HLUPV_Blocks` library uses the
`HLUPV_ECAD_AUTHORING` KiCad environment variable, so the project does not
store a machine-specific authoring path. Set it in KiCad's
**Preferences → Configure Paths** to the root of your ECAD authoring checkout.
Released symbols and footprints use the pinned `design/ecad-library`
submodule. Draft symbols, footprints, models and records are copied into
tracked `design/drafts/` paths in this workbench.
Initialize with an explicit attested ECAD release, for example
`hw block init workbench --library-tag v1.2.3`. A preview base is available
only by explicitly supplying `--preview-commit <full-SHA>` and is provisional.
The commit pin is recorded in the workbench Git history. `design/resources`
includes the portable print theme required by `hw export`.

## Workflow

1. In the ECAD authoring checkout, create draft components with
   `hw part new ... --no-submit`.
2. From this workbench, import or refresh board-local snapshots:

   ```sh
   hw library add HLUPV-PART-ID
   hw library refresh HLUPV-PART-ID
   ```

3. Open `design/Board.kicad_pro`. In the Schematic Editor, open
   **View → Panels → Design Blocks**. Build and save the reusable schematic
   under a revisioned name such as `Sensor_Input_RC_R1`.
4. Save the matching placement and routing to the same block from PCB Editor
   when layout matters. Add a `README.md` to the `.kicad_block` folder.
5. Validate from the ECAD authoring checkout:

   ```sh
   uv run --locked python tools/library.py check
   ```

Submit component drafts with `hw part submit`. Submit the design-block files
through a normal ECAD library pull request. Board-local snapshots can be
reviewed and committed with the workbench; they never modify the submodule.

The workbench is not a board design and should not be used for fabrication.
