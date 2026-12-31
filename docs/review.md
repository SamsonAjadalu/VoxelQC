# Review guide

## Try your first review

1. Run `voxelqc --demo` and open the address printed in your terminal. Keep the terminal open.
2. Choose **Synthetic anatomy review** under **QC task**. Select **demo-02** in **Cases**.
3. Choose **Interactive** and inspect the red mask. If the case is **Unreviewed**, choose **Flag** once. Clicking the active decision again clears it.
4. Expand **Flag details**, choose **Other** and enter a practice note. Choose **Save details** and wait for confirmation.
5. Use **Export QC results** to check your note in the CSV. Press **Ctrl+C** in the terminal when you finish.

To review your own scans, [create a workspace from a folder](configuration.md#create-a-workspace-from-a-folder). For rating scales and tables, see [workspace builder settings](workspace-builder.md).

## Find and inspect a scan

Choose a task, then use **Cases** to find an identifier, filter by review status, or sort by a metric. Choose a visit or run if the case has several. Click a case row, focus the previous or next case button, or click an empty workspace area outside the scan to use **← / →** for case navigation. Reloading restores the selected task and case. Expand **Config** to see the configuration, dataset root, and how many cases had the required review image at startup. The viewer checks the image when you open each case.

When the selected participant has no scan in a new task, the viewer prompts you to choose a case. Use **Cases** to pick one or **Next** to open the first available case.

**Review summary** counts all cases matching the current case search or active review queue. Clear the search to restore the task totals. The review-status filter changes which cases appear in the list while the summary retains the breakdown across all three statuses.

- **Mosaic** generates slices from the selected volume or volumes. Use **Viewer** to choose automatic slice selection or enter positions in millimetres. Dense mosaics can scroll within the image panel.
- **Interactive** opens orthogonal slices. Click or drag on a slice to move the crosshair, hold **Shift** while dragging to pan, and scroll over a slice to step through it. You can also use **← / →** on a focused slice, choose **L / R**, **A / P**, or **S / I** in **Viewer**, or enter RAS coordinates and press Enter. **Viewer → Scan navigation → 3D view** opens a rotatable volume in the active pane. Your choice of Mosaic or Interactive follows you between MRI tasks in the current workspace session.
- **Viewer** shows the active layer's colormap, **Darkest** and **Brightest** values, overlay opacity when applicable, and zoom. Use **Fit** to restore default framing and **Reset view** to restore the task defaults. Moving between cases keeps the current reading position where possible. A new subject opens with its own initial crosshair.
- The layer's **Options → Show header** displays the source dimensions, spacing, orientation, data type, and timing. The same details are in **Cases → Source images**. A NIfTI without a coded spatial transform uses centered image-relative coordinates. **Reset contrast** returns to the configured or automatic intensity range. A positive **Darkest** value also suppresses low signal connected to image edges. The base renders that region black, and unsigned overlays render it transparent. The voxel readout uses the original intensities.

The **Cases** and **Viewer** buttons open or close the sidebar. On narrow screens they open a bottom drawer. Drag the edges of the sidebar, scan, figures, timelines, or drawer to resize them. A middle divider resizes paired panes. Drag the divider above **Voxel signal** up to enlarge the graph or down to enlarge the scan. Use arrow keys on a focused divider, and double-click or press Enter to restore its default.

## Work with multiple images

For named MRI tasks, use **Underlay** to select one base or **None**, and check the images to stack in **Overlays**. If there is no underlay, the first selected layer in YAML order supplies the grid. Compatible layers draw in order. Click a layer's name to choose its appearance controls in **Viewer**. Use **View separately** to inspect every selected readable image, including those on different grids. Large Interactive grids show six images per page. **Back to stack** returns to your previous layer choices. Choices carry across cases and unavailable images can be restored on a case where they are present.

![Interactive slices of the MNI152 T1 template with Brain mask checked in the Overlays menu](images/overlay-review.png)

The anatomy and brain mask shown here come from the ICBM 152 nonlinear asymmetric 2009c template by Fonov and colleagues, distributed through TemplateFlow. Copyright (C) 1993–2004 Louis Collins, McConnell Brain Imaging Centre, Montreal Neurological Institute, McGill University. [Template and license](https://www.templateflow.org/templates/MNI152NLin2009cAsym/)

In a stack, compatible images on different grids are resampled onto the base image. Interactive uses NiiVue's GPU resampling, and Mosaic uses nearest-neighbor sampling in the Python renderer. Source volumes and voxel values are preserved. Values outside a layer's field of view are unavailable. Verify anatomical registration before interpreting a resampled overlay.

If an overlay cannot be stacked, its reason appears in the Overlays menu and above the scan. An overlay with only zero or nonfinite values is identified beside the scan while other layers remain visible. A required review image with no finite values cannot be passed, and the case can still be flagged.

Paired mosaics with matching grids share slice positions and linked scrolling. Different grids stay independent in separate panes. In Interactive, **Mask outline** shows a binary mask's boundary. **A/B blink** alternates static images at the same position. Once the required image appears, Pass and Ratings stay available throughout a valid comparison. When reduced motion is enabled, use manual A/B comparison. Inspect landmarks to assess alignment.

For a signed overlay, **Hide below magnitude** hides values near zero on both sides and **Full color at magnitude** sets where the color reaches full strength. Leave the latter blank for automatic scaling.

Figure tasks show one image initially. Use **Side by side** to compare two. For larger collections, pick the two figures above the images.

An MRI task can also contain saved figures. Open **Supporting figures** below the scan and choose a figure if several are configured. The choice follows the case in both viewer modes, and the divider resizes the figure panel. Missing figures are identified within that panel. A saved flag view includes the currently displayed supporting figure and checks its source revision when reopened.

## Review a time series

Use **Prev**, **Play**, **Next**, or the frame field by the scan. **← / →** step frames when a frame button or the frame field has focus. While editing the frame number, use the normal input controls and press Enter to select it. **Voxel signal** plots the sample at the crosshair over time. Click the graph to jump to a frame, or use **← / →** when the graph has focus. Each 4D layer has its own frame. Controls and voxel signal follow the selected layer. For two displayed series, **Compare signals** shows both with independent axes and frame controls.

The first frame of a newly selected case is frame 1. Mosaic uses the frames last shown in Interactive and labels them. Flagging a case pauses playback. A configured timeline displays values from its source CSV or TSV, including units where supplied. Click a trace or use the arrow keys to open a frame. The cursor follows playback and scrubbing. Elapsed time appears when the image specifies temporal units.

## Save a review

Click **Pass** or **Flag** to record a decision. Passing and scoring require the task's review image to be displayed. For MRI tasks, this is the starting underlay, or the first starting overlay if the task starts without an underlay. For figure tasks, it is the first figure. Use **Flag** to report an unavailable image or an empty frame. Clicking the selected status again returns the case to **Unreviewed**. Under **Flag details**, record a reason or note and use **Save details**. Drafts stay with their case when navigating or reloading the same tab. If another tab changed the note while you were editing, compare both versions before saving. **Previous flag details** shows the last saved reason and notes after a status change, and these reappear when the case is flagged again.

If VoxelQC cannot confirm a save, keep the tab open. Check the pending decision and notes. Select **Retry save** when the connection returns. Copy pending notes before relaunching an expired [remote workspace](configuration.md#recover-a-remote-review).

Flagging a loaded view records its displayed frames and settings with the relevant slice, camera, zoom, and pan information. **Open saved view** restores the evidence, including the page of a large Interactive grid. **Replace saved view** updates it. For a flag created before the view was ready, use **Save current view**. If a required source image changes, the viewer reports when the old view cannot be restored.

![A flagged demo case with its reason, note, and restored scan view after choosing Open saved view](images/saved-review-view.png)

Use **Config** to [check input matches](configuration.md#pipeline-flags-and-manual-ratings) before review. When the task supplies an imported flag list, **Pipeline flagged** shows its available reason and note. Open its queue in **Cases**. Reviewer Pass or Flag decisions are independent of the imported flag. Optional **Ratings** record configured criteria independently of status. **QC information** shows metadata, and **Choose columns** controls which fields are visible.

**Export image** saves the selected panels at their source PNG or canvas resolution. **Export QC results** writes a CSV of the workspace's reviewable cases and their current decisions. Use `case_id` to distinguish cases even when spreadsheet escaping makes their displayed identifiers identical. Saved evidence and active flag details are included where applicable. The export controls list unsaved drafts in this tab. Use **Open draft** to return to the case and **Save details** to include the changes in a new export. If the scan was replaced, the earlier draft is available to read only. Closing the tab can discard drafts.

CSV downloads prefix formula-like text with an apostrophe for spreadsheet use. In numeric measurements, signed missing values such as `-inf` and `+NaN` export as `NA` so the missing-value filter still finds them on reimport. The saved reviews, in-app metadata and generated metric provenance retain the original values.

Local reviews are stored in SQLite under `~/.local/share/voxelqc` by default. Two local YAML files can share reviews when the dataset, task, case and input versions match. For independent reviews, give each reviewer a separate `--state` directory and reuse it on each launch. For cluster sessions, follow [Recover a remote review](configuration.md#recover-a-remote-review).

When a case opens with changed inputs, it needs a fresh review. **Previous reviews** downloads archived decisions, including older records with an unknown input version. Moving a dataset or renaming a task can change its review identity. The Mosaic and volume cache is separate under `~/.cache/voxelqc`, and `--cache` sets its location. On first voxel-signal use, a compressed run can take approximately its uncompressed size in cache space.

## Explore Group QC

Run `voxelqc measurements.csv` or `voxelqc measurements.tsv` for a table by itself. In a YAML workspace, open **Group QC** beside **Cases** and **Viewer**. **QC table** switches between available tables and **Case workspace** returns to the scan viewer. **Data source** shows the active file.

A [named input table](configuration.md#metadata-and-group-qc) appears automatically. Check the row counts before interpreting the plot. A chart of four runs from one person counts four observations. Select the participant table to count that person once. Expand **Data source** for match examples.

If the task calculates measurements, choose the table with **Compute metrics**, or follow the link in **QC information**. A matching per-run CSV can show motion and calculated tSNR together. Measurements with different identifiers get a separate table. Start the calculation and follow its progress or cancel it. When it finishes, **Export metrics CSV** downloads values and case IDs. **Provenance** shows the measurement definitions, image paths and source versions. Its `field_sources` map identifies the original table and column for each imported field. When fields share a name, the broader table takes priority, with table names breaking ties. A joined table always keeps its own original headers. Edited images require a fresh calculation. Reopen the workspace after changing the YAML or file list.

Under **Data table**, use **Visible columns** to hide fields while keeping them available for charts, filters and **Export table CSV**. Set chart metrics and **Group by** independently. The browser remembers these choices per workspace and table, and the viewer's **Choose columns** per task. Return at the same address in the same browser profile. A different port, host or profile can give you the defaults. Shared chart links can open a different view without changing your preferences.

| Plot | What it shows |
| --- | --- |
| **Distribution** | The number of rows in each range of a measurement, the individual values, the median, and the middle 50%. Hover, tap, or focus a bar to see the count and its share within the group. |
| **Scatter** | Two measurements for each observation. Use **Group by** to distinguish groups from a table column. |
| **Heatmap** | Rows against selected metrics. Colors show distance from each metric's mean in sample standard deviations. Cell text gives the source value, with an indicator for missing entries. |
| **PCA** | The first two component scores from standardized metrics. Axis percentages give the share of variation explained. **Component loadings** shows each metric's contribution to each component. An eligible 2D result needs at least three complete observations and two independent components. The plot reports missing and constant inputs it omits. |

Use **Row details** to inspect the current observation and its linked scan, when available. **Find a row** searches identifiers, category values, and row numbers such as `#110`. **Only rows with a linked case** narrows the list while the chart still shows the cohort. Hover over chart points, or focus the chart and use arrow keys to move between them. Click or press Enter to open a unique scan. If the row matches several scans, choose one under its task in **Row details**. For overlapping points, select the intended observation first. Missing or conflicting identifiers are explained beside the row.

![Group QC scatterplot with a high-displacement demo point selected and the Open case link visible in Row details](images/group-qc-case-link.png)

In this demo, hover over the point at 3.2 mm and use **Open case** in **Row details** to inspect the linked scan.

### Review selected scans

1. Expand **Build a review queue**. Choose a column, match an exact value, numeric range or missing value and click **Apply filter**. The full chart stays visible and matching rows are highlighted. Alternatively use **Select rows** on the chart or the **Queue** checkboxes in the table, then **Preview queue**.
2. If several tasks match, choose the tasks to include or **Select all**. Check the unique scan count, existing decisions and any unresolved rows. Each scan appears once.
3. Choose **Start unreviewed** to skip cases with a saved Pass or Flag, or **Start all** to include them. A rating alone leaves a case unreviewed. VoxelQC checks decisions again at launch and keeps the resulting queue in order as you work.
4. Use **Next** and **Previous** to move through the queue. **Back to Group QC** waits for pending saves. Use **Resume review queue** to return to the same case in that tab.
5. **Export queue CSV** covers the full selection, including previously reviewed cases and unresolved rows. A filter never assigns a review decision.

### Continue after a restart

Open the same workspace with the same review state and go to **Group QC**. The saved queue shows its source table, reviewed count and remaining count. **Continue review** opens the first unreviewed case in the saved order. If all cases are complete, **Review again** starts at the beginning.

If you see **Resume review queue** in the open panel, collapse **Build a review queue** to see the saved queue controls. **Dismiss** forgets the queue and keeps all reviews.

Starting another queue replaces the saved queue for this workspace. Previewing or exporting a selection leaves it intact. If the table or linked scans have changed, check the current inputs and build a new queue.

**Print report** opens the browser's print preview for the current chart and its settings. For paged charts the report covers the displayed page.

For standalone tables, a column of local PNG, JPEG, SVG, NIfTI, or FreeSurfer image paths can link rows to cases. Paths resolve inside the table's directory or the supplied `--root`, using the exact path text. Review exports include the source table, one-based row number, and case ID. A unique `observation_id` keeps each review attached when QC values change, rows are reordered, or other rows are added. Changing an observation's identifiers or image references creates a new review identity. Without an `observation_id`, the link uses identifiers, pipeline fields, and image paths. Duplicate identities can still be explored in the chart. Give them distinct IDs to review them separately. Older reviews that cannot be matched safely remain in the database and are reported in Group QC. Generated metrics for fixed-path analysis images can link to image inspection. Review queues use case-scoped tasks.
