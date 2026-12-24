# Design-block workbench

This is a disposable KiCad project for developing and testing shared design
blocks. The project-specific `HLUPV_Blocks` library uses the
`HLUPV_ECAD_AUTHORING` KiCad environment variable, so the project does not
store a machine-specific authoring path. Set it in KiCad's
**Preferences → Configure Paths** to the root of your ECAD authoring checkout.
Symbols and footprints use the pinned `design/ecad-library` submodule and its
local draft overlay.

## Workflow

1. In the ECAD authoring checkout, create draft components with
   `hw part new ... --no-submit`.
2. From this workbench, stage them for the preview:

   ```sh
   hw library add HLUPV-PART-ID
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
through a normal ECAD library pull request. After publication, a board adopts
the release with `hw library update <release-tag>`.

The workbench is not a board design and should not be used for fabrication.
