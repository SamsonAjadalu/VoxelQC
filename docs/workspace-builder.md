# Optional settings in the workspace builder

Start with **Use this folder and find files**. Add a review task and check the paths. Open any of the following sections before **Preview matches**. To change a local YAML workspace later, open **Config** in the viewer and choose **Edit workspace**.

If a fixed reference also matches a subject pattern in the same task, preview identifies the file and uses it only as a reference. Remove the fixed path to include that file as a case. A participant-level reference shared by several visits still counts as one shared image when you add an alternative filename.

When editing a workspace with pipeline flags, figures or timelines, check **Input matches in preview** for each task. **Show examples** helps find mismatched identifiers and files with no linked case. The counts describe the files found during discovery. They do not check image quality or whether a report opens successfully.

## Metadata

Choose a discovered CSV or TSV or enter its path relative to the dataset folder. Select **Add table**. Give the table a recognizable name and check the suggested subject, session and run columns. If you change the file path later, select **Read headers** to see the new columns. The original table stays on disk.

Choose identifiers that describe one row in the table.

| One row per | Columns to select | Where values appear |
| --- | --- | --- |
| Participant | Subject | Every matching visit and run |
| Visit | Subject and session | Every matching run at that visit |
| Run within a visit | Subject, session and run | The corresponding run |

Values must match exactly. For example, `001` and `1` identify different participants. Keep **All case tasks** to share the table or choose **Selected tasks** and check the relevant tasks. Renaming a task in the builder keeps this selection attached to it.

Choose **Add metric details** to give a measurement column a label, unit or description. Named tables appear in Group QC automatically. Choose visible fields in the viewer and adjust charts in Group QC.

**Preview matches** counts each matched table row once, even when it applies to several cases. Unused rows have no matching scan. The final column counts scans with no usable row. Duplicate and incomplete identifiers leave values unavailable. Check the examples, correct the file or mapping, and preview again.

Quoted fields may span several lines. If a quote is left open, check the filename and starting line in the error, close the field and preview again.

Older workspace and task tables keep their original structure, including configured columns and inherited Group QC settings. You can change their files and identifiers. If you change the dataset folder, preview checks that the tables and configured columns exist in the new folder. A workspace with one legacy shared table needs conversion to named tables in YAML before you can add more shared tables. Check the existing Group QC definitions when converting.

## Ratings

Select a task with a subject path. Open **Ratings**, choose **Add criterion** and enter a name. Choose text, numeric scores or scores with labels. For example, a motion criterion might use 0 for “None” and 2 for “Visible”. Add or remove choices to fit the scale.

Give each criterion a distinct name and use distinct text labels on its scale. If a choice is called “Unscored”, choose **Unscored (clear rating)** to remove the value.

The builder assigns an ID when saving a new criterion. Editing its name keeps that ID. Previously recorded choices remain in the review data even when the scale changes. The viewer marks a retired choice as saved. When you change dataset folders, preview checks the selected dataset for existing scales. Another workspace can share matching ratings. If an existing ID has a different meaning in the selected dataset, remove that criterion and add it again so the builder can assign a new ID.

Removing a criterion hides its control while preserving its recorded values. If you add it again as a new criterion, the builder avoids IDs already used for saved ratings on that task. This check covers dataset folders opened with this workspace since the update, even if you renamed the task.

If two YAML files use the same dataset, task and review storage, each shared criterion ID must have the same name and choices in both files. Changing the menu order is fine. For a different scale, give it a new criterion ID or use a separate `--state` directory for independent reviews.

## Calculate QC metrics

In an MRI task, choose **Add measurement**, give it a name and select its inputs from the configured images. Add masks as MRI paths before selecting them here.

| Measurement | Inputs |
| --- | --- |
| Image intensity | One image and an optional region mask |
| Mask volume | One binary 3D mask |
| Mask overlap | Two aligned binary masks |
| Image correlation | Two registered 3D images of the same contrast and an optional region mask |
| Temporal quality | A 4D time series with at least two frames and an optional region mask |

Preview checks the configuration and matched paths. Start the calculation in Group QC after saving. The calculation checks the image data, masks and grids and reports problems per case.

See [Workspace configuration](configuration.md) for the YAML format and details about review history.
